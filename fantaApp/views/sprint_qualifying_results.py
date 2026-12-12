"""Risultati delle Qualifiche Sprint dentro il campionato (#197, epica #194).

Classifica ufficiale dello shootout del venerdì e il proprio pronostico sui tre
slot (SQ1, SQ2, SQ3). Gli esiti seguono il livello calcolato dal servizio
(bonuses.get_sprint_qualifying_bonus) sulla griglia della Sprint, penalità
incluse: la pagina non rifà il calcolo e non conosce le fasce, così resta giusta
quando il servizio cambia (fasce del 2026, #257; cascata). Un modulo a parte,
uno per pagina come le altre view (#55).
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from ..models import PlayerSprintQualifyingChoice, Qualifying, RaceStartingGrid
from ..services import bonuses
from . import session_state as ss
from .all_choices.links import results_session_bar
from .dashboard import _CHOICE_SLOT_LABELS, _weekend_sessions
from .qualifying_results import _lap_time, _sort_by_grid
from .weekend import _base_context, _breadcrumb, _origin_query
from .weekend_teams import use_weekend_teams
from .championship.access import championship_visible

# Slot in ordine di cascata, col livello del servizio che li supera tutti fino
# a lì: con sq2_hit sono indovinati SQ1 e SQ2.
SHOOTOUT_SLOTS = (("sq1", "sq1_hit"), ("sq2", "sq2_hit"), ("sq3", "sq3_hit"))


def _shootout_ticks(level):
    """[(etichetta, indovinato)] per SQ1, SQ2 e SQ3, a cascata dal livello del
    servizio, come qualifying_results._level_ticks (#196): ✓ fino al livello
    raggiunto, ✗ dopo."""
    levels = [slot_level for _, slot_level in SHOOTOUT_SLOTS]
    reached = levels.index(level) if level in levels else -1
    return [
        (code.upper(), index <= reached)
        for index, (code, _) in enumerate(SHOOTOUT_SLOTS)
    ]


def _shootout_pick(player, qualifying):
    """Pronostico dei tre slot, con la posizione in griglia Sprint del pilota
    scelto e l'esito. None per chi non ha scelto: per lui il servizio dà
    comunque «made» (#240), quindi la pagina non ne deduce nulla."""
    choices = {
        choice.selection_slot: choice
        for choice in PlayerSprintQualifyingChoice.objects.filter(
            player=player, qualifying=qualifying
        ).select_related("driver", "driver__team")
    }
    if not choices:
        return None
    grid = dict(
        RaceStartingGrid.objects.filter(
            race__weekend=qualifying.weekend, race__type="sprint"
        ).values_list("driver_id", "position")
    )
    bonus = bonuses.get_sprint_qualifying_bonus(player=player, qualifying=qualifying)
    # Senza griglia il livello del servizio non dice ancora nulla.
    ticks = _shootout_ticks(bonus["level"]) if grid else None
    slots = []
    for index, (code, _) in enumerate(SHOOTOUT_SLOTS):
        choice = choices.get(code)
        slots.append(
            {
                "code": code.upper(),
                "label": _CHOICE_SLOT_LABELS[code],
                "driver": choice.driver if choice else None,
                "grid_position": grid.get(choice.driver_id) if choice else None,
                "hit": ticks[index][1] if ticks else None,
            }
        )
    return {
        "slots": slots,
        "ticks": ticks,
        "grid_available": bool(grid),
        "points_modifier": bonus["points_modifier"],
        "credit_discount": bonus["credit_discount"],
    }


@login_required
@championship_visible
def sprint_qualifying_results(request, championship_id, weekend_id, event_id):
    champ, weekend, player = _base_context(request, championship_id, weekend_id)
    qualifying = get_object_or_404(
        Qualifying, pk=event_id, weekend=weekend, type="sprint"
    )

    results = list(
        qualifying.qualifying_entries.select_related("driver", "driver__team").order_by(
            F("position").asc(nulls_last=True), "driver__last_name"
        )
    )
    state = ss.session_state(qualifying, has_results=bool(results))
    if state == ss.NOT_STARTED:
        messages.info(request, "I risultati si vedono dal via.")
        return redirect(
            reverse("weekend_details", args=[champ.pk, weekend.pk])
            + _origin_query(request)
        )

    pick = _shootout_pick(player, qualifying) if player else None
    # Nella classifica i piloti scelti portano le posizioni del loro turno (#381).
    slot_by_driver_id = {
        slot["driver"].id: slot["label"]
        for slot in (pick["slots"] if pick else [])
        if slot["driver"]
    }
    for entry in results:
        entry.q1 = _lap_time(entry.q1_time)
        entry.q2 = _lap_time(entry.q2_time)
        entry.q3 = _lap_time(entry.q3_time)
        entry.picked_slot = slot_by_driver_id.get(entry.driver_id)
    has_grid = _sort_by_grid(results, weekend, "sprint")

    picked_drivers = [slot["driver"] for slot in pick["slots"]] if pick else []
    use_weekend_teams(
        weekend,
        [entry.driver for entry in results] + [d for d in picked_drivers if d],
    )

    return render(
        request,
        "fantaApp/sprint_qualifying_results.html",
        {
            "championship": champ,
            "weekend": weekend,
            "breadcrumb": _breadcrumb(
                request, champ, weekend, "Risultati Qualifiche Sprint"
            ),
            # Risultati delle altre sessioni del weekend (#283)
            "session_bar": results_session_bar(
                request,
                champ,
                weekend,
                ("qualifying", "sprint"),
                _weekend_sessions(weekend),
            ),
            "event": qualifying,
            "session_state": state,
            "has_grid": has_grid,
            "results": results,
            # None per chi non gioca: vede solo la classifica ufficiale.
            "player": player,
            "pick": pick,
        },
    )

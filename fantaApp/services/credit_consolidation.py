from django.db import transaction

from ..models import Championship, ChampionshipPlayer, PlayerRaceChoice, Weekend
from . import helper, rules


def consolidate_race_credits_if_started(*, race) -> int:
    """
    Consolida (addebita definitivamente) i crediti prenotati per le scelte di UNA
    singola race, per TUTTI i giocatori, MA SOLO SE l'orario ufficiale FIA di
    inizio gara (race.weekend.race_start / sprint_start) e' gia' trascorso.

    E' un controllo ridondante lato server: la UI blocca gia' le modifiche alla
    scelta quando event_started e' True, ma questa funzione garantisce il
    consolidamento anche se qualcuno bypassasse la UI.

    Nota: usiamo l'orario ufficiale FIA di partenza, non l'orario di partenza
    effettivo/reale (che potrebbe slittare per bandiera rossa, pioggia, ecc.).
    Per la v1 va bene cosi'; in futuro si potra' raffinare.

    Returns:
        Numero di PlayerRaceChoice consolidate in questa chiamata.

    # (race.weekend.race_start / sprint_start) usato da helper._event_has_started,
    # cosi' da consolidare i crediti appena l'orario ufficiale e' trascorso.
    """
    if not helper._event_has_started(race):
        return 0

    pending_choices = list(
        PlayerRaceChoice.objects.select_for_update()
        .select_related("player", "race", "race__weekend")
        .filter(
            race=race,
            credit_applied=False,
        )
    )

    if not pending_choices:
        return 0

    totals_by_player_id = {}
    for choice in pending_choices:
        totals_by_player_id[choice.player_id] = (
            totals_by_player_id.get(choice.player_id, 0) + choice.spent_amount
        )

    players = {
        championship_player.id: championship_player
        for championship_player in ChampionshipPlayer.objects.select_for_update().filter(
            id__in=totals_by_player_id
        )
    }

    for player_id, total_spent in totals_by_player_id.items():
        championship_player = players[player_id]
        championship_player.available_credit -= total_spent
        championship_player.save(update_fields=["available_credit"])

    PlayerRaceChoice.objects.filter(
        id__in=[choice.id for choice in pending_choices]
    ).update(credit_applied=True)
    return len(pending_choices)


@transaction.atomic
def consolidate_race_credits(*, race):
    return consolidate_race_credits_if_started(race=race)


@transaction.atomic
def apply_cancelled_gp_credits(*, season) -> list:
    """
    Aligns the credits of every championship of `season` with the cancelled
    Grand Prix (Weekend.deleted_at, #161): CANCELLED_GP_CREDIT is taken for
    each new cancellation and given back for each recovered Grand Prix.

    Safe to run again: Championship.cancelled_gp_applied records what was applied.

    Returns:
        (player, old credit, new credit) for every player whose credit changed.
    """
    cancelled = Weekend.objects.filter(season=season, deleted_at__isnull=False).count()
    changes = []
    for championship in Championship.objects.select_for_update().filter(year=season):
        delta = (cancelled - championship.cancelled_gp_applied) * rules.CANCELLED_GP_CREDIT
        if not delta:
            continue
        for player in championship.participants.select_for_update():
            old_credit = player.available_credit
            # ponytail: a player stopped at 0 gets the full credit back on recovery,
            # track the amount actually taken per player if that ever matters
            player.available_credit = max(old_credit - delta, 0)
            player.save(update_fields=["available_credit"])
            changes.append((player, old_credit, player.available_credit))
        championship.cancelled_gp_applied = cancelled
        championship.save(update_fields=["cancelled_gp_applied"])
    return changes

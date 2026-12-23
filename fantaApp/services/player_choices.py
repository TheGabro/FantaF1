"""
Funzioni per le scelte dei giocatori (choose_*).
La logica di calcolo bonus è in bonuses.py, la logica costi in costs.py.
"""

from collections import Counter

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..models import (
    ChampionshipPlayer,
    Driver,
    PlayerChoiceNotice,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingPenalty,
    PlayerRaceChoice,
    PlayerSprintQualifyingChoice,
    QualifyingResult,
)
from . import bonuses, costs, rules


# ============================================================================
# Costo delle scelte gara (shared by the choices and the cost recompute)
# ============================================================================


def get_sprint_race_spent_amount(
    *, player, race, driver_ids, options_by_driver_id
) -> int:
    """Sprint race cost: grid cost minus the sprint qualifying discount."""
    qualifying = race.weekend.qualifyings.filter(type="sprint").first()
    qualifying_bonus = bonuses.get_sprint_qualifying_bonus(
        player=player, qualifying=qualifying
    )

    base_cost = sum(options_by_driver_id[driver_id]["cost"] for driver_id in driver_ids)
    # Lo sconto non può portare il costo sotto zero: nessun guadagno di crediti.
    return max(base_cost - qualifying_bonus["credit_discount"], 0)


def get_regular_race_spent_amounts(
    *, player, race, driver_ids, pupillo_driver_id, options_by_driver_id
) -> tuple[dict, dict]:
    """
    Grand Prix cost of each selected driver: grid + standings cost, pupillo
    discount and qualifying bonus. Returns (spent amount by driver id, qualifying bonus).

    Rulebook D.2: the part of the pupillo discount exceeding the pupillo's cost
    reduces the other driver's cost, never below 0. The qualifying malus is added
    afterwards, so the pupillo discount never offsets it (p.13).
    """
    pupillo_excess = 0
    if pupillo_driver_id is not None:
        pupillo_option = options_by_driver_id[pupillo_driver_id]
        pupillo_excess = max(
            pupillo_option.get("pupillo_discount", 0) - pupillo_option["cost"], 0
        )

    selected_costs_by_driver_id = {}
    for driver_id in driver_ids:
        option = options_by_driver_id[driver_id]
        if driver_id == pupillo_driver_id:
            selected_costs_by_driver_id[driver_id] = option.get(
                "pupillo_cost", option["cost"]
            )
        else:
            selected_costs_by_driver_id[driver_id] = max(
                option["cost"] - pupillo_excess, 0
            )

    qualifying_bonus = bonuses.get_race_bonus(player=player, race=race)
    adjusted_costs_by_driver_id = bonuses.apply_race_credit_change(
        costs_by_driver_id=selected_costs_by_driver_id,
        credit_change=qualifying_bonus["credit_change"],
    )
    return adjusted_costs_by_driver_id, qualifying_bonus


# ============================================================================
# Credits of a race choice and the last outbrake (#341)
# ============================================================================


def check_race_choice_credit(*, player, race, total_spent_amount) -> None:
    """
    Refuse a race choice the player cannot pay, then record the last outbrake:
    the choice that takes the balance below zero (down to MIN_CREDIT), once
    per season. Changing that choice to one that stays at or above zero
    gives the last outbrake back.
    """
    if not costs.can_player_choose(player=player, race=race):
        if costs.has_used_last_outbrake(player=player, race=race):
            raise ValidationError(
                "Hai già usato l'ultima staccata e hai finito i fantamilioni: non puoi più fare scelte."
            )
        raise ValidationError(
            f"Sei sotto i {rules.MIN_CREDIT} fantamilioni: non puoi più fare scelte."
        )

    spendable_credit = costs.get_player_spendable_credit(
        player=player, exclude_race=race
    )
    balance = costs.get_player_balance(player=player, exclude_race=race)
    if total_spent_amount > spendable_credit:
        # The spendable credit includes the last outbrake margin: say so (#341)
        if costs.has_used_last_outbrake(player=player, race=race):
            raise ValidationError(
                f"Crediti insufficienti: questa scelta costa {total_spent_amount} fantamilioni, "
                f"ma ne hai {balance}."
            )
        raise ValidationError(
            f"Crediti insufficienti: questa scelta costa {total_spent_amount} fantamilioni. "
            f"Ne hai {balance} e con l'ultima staccata puoi scendere al massimo a "
            f"−{-rules.MIN_CREDIT}: puoi spenderne al massimo {spendable_credit}."
        )

    if balance - total_spent_amount < 0:
        player.last_outbrake_race = race
    elif player.last_outbrake_race_id == race.id:
        player.last_outbrake_race = None
    else:
        return
    player.save(update_fields=["last_outbrake_race"])


# ============================================================================
# Scelta piloti gara sprint
# ============================================================================


@transaction.atomic
def choose_sprint_race_drivers(*, player, race, drivers):
    if race.type != "sprint":
        raise ValidationError(
            "La scelta crediti e griglia e' disponibile solo per la Sprint Race."
        )

    selected_drivers = list(drivers)
    if len(selected_drivers) != 1:
        raise ValidationError(
            "Devi selezionare esattamente 1 pilota per la Sprint Race."
        )

    driver_ids = [driver.id for driver in selected_drivers]

    options_by_driver_id = {
        option["driver"].id: option
        for option in costs.get_sprint_race_driver_options(race=race)
    }

    missing_driver_ids = [
        driver_id for driver_id in driver_ids if driver_id not in options_by_driver_id
    ]
    if missing_driver_ids:
        raise ValidationError(
            "La griglia sprint non e' disponibile per uno o piu' piloti selezionati."
        )

    total_spent_amount = get_sprint_race_spent_amount(
        player=player,
        race=race,
        driver_ids=driver_ids,
        options_by_driver_id=options_by_driver_id,
    )
    check_race_choice_credit(
        player=player, race=race, total_spent_amount=total_spent_amount
    )

    PlayerRaceChoice.objects.filter(player=player, race=race).exclude(
        driver_id__in=driver_ids
    ).delete()

    for driver in selected_drivers:
        PlayerRaceChoice.objects.update_or_create(
            player=player,
            race=race,
            driver=driver,
            defaults={
                "spent_amount": total_spent_amount,
                "credit_applied": False,
                "is_pupillo": False,
            },
        )

    return total_spent_amount


# ============================================================================
# Scelta piloti gara regular (Grand Prix)
# ============================================================================


@transaction.atomic
def choose_regular_race_drivers(*, player, race, drivers, pupillo_driver):
    if race.type != "regular":
        raise ValidationError(
            "La scelta del pupillo e' disponibile solo per il Grand Prix."
        )

    selected_drivers = list(drivers)
    if len(selected_drivers) != 2:
        raise ValidationError(
            "Devi selezionare esattamente 2 piloti per il Grand Prix."
        )

    driver_ids = [driver.id for driver in selected_drivers]
    if len(driver_ids) != len(set(driver_ids)):
        raise ValidationError(
            "Non puoi selezionare lo stesso pilota piu' di una volta."
        )

    if pupillo_driver.id not in driver_ids:
        raise ValidationError("Il pupillo deve essere uno dei 2 piloti selezionati.")

    options_by_driver_id = {
        option["driver"].id: option
        for option in costs.get_race_driver_options(race=race, player=player)
    }

    missing_driver_ids = [
        driver_id for driver_id in driver_ids if driver_id not in options_by_driver_id
    ]
    if missing_driver_ids:
        raise ValidationError(
            "La griglia del Grand Prix non e' disponibile per uno o piu' piloti selezionati."
        )

    pupillo_discount = options_by_driver_id[pupillo_driver.id].get(
        "pupillo_discount", 0
    )
    adjusted_costs_by_driver_id, qualifying_bonus = get_regular_race_spent_amounts(
        player=player,
        race=race,
        driver_ids=driver_ids,
        pupillo_driver_id=pupillo_driver.id,
        options_by_driver_id=options_by_driver_id,
    )
    total_spent_amount = sum(adjusted_costs_by_driver_id.values())

    check_race_choice_credit(
        player=player, race=race, total_spent_amount=total_spent_amount
    )

    PlayerRaceChoice.objects.filter(player=player, race=race).exclude(
        driver_id__in=driver_ids
    ).delete()

    for driver in selected_drivers:
        option = options_by_driver_id[driver.id]
        is_pupillo = driver.id == pupillo_driver.id
        spent_amount = adjusted_costs_by_driver_id[driver.id]

        PlayerRaceChoice.objects.update_or_create(
            player=player,
            race=race,
            driver=driver,
            defaults={
                "spent_amount": spent_amount,
                "credit_applied": False,
                "is_pupillo": is_pupillo,
            },
        )

    return {
        "total_spent_amount": total_spent_amount,
        "pupillo_discount": pupillo_discount,
        "qualifying_bonus_credit_change": qualifying_bonus["credit_change"],
        "qualifying_bonus_points_multiplier": qualifying_bonus["points_multiplier"],
        "qualifying_bonus_level": qualifying_bonus["level"],
    }


# ============================================================================
# Qualifying choices deleted by set_seat
# ============================================================================


def pending_choice_notices(player):
    """Qualifying choices of the player deleted by set_seat, while the player
    can still choose again: qualifying not started (start time as in
    helper.event_start), no results, Grand Prix not cancelled."""
    if player is None:
        return []
    now = timezone.now()

    def starts_later(field):
        field = f"qualifying__weekend__{field}"
        return Q(**{f"{field}__isnull": True}) | Q(**{f"{field}__gt": now})

    sprint = Q(qualifying__type="sprint")
    not_started = (sprint & starts_later("sprint_qualifying_start")) | (
        ~sprint & starts_later("qualifying_start")
    )
    return list(
        PlayerChoiceNotice.objects.filter(
            not_started,
            player=player,
            qualifying__qualifying_entries__isnull=True,
            qualifying__weekend__deleted_at__isnull=True,
        )
        .select_related("removed_driver", "qualifying__weekend")
        .order_by("qualifying__weekend__round_number", "-qualifying__type")
    )


def _clear_choice_notices(*, player, qualifying) -> None:
    """A new choice answers the notice: the banner goes away."""
    PlayerChoiceNotice.objects.filter(player=player, qualifying=qualifying).delete()


# ============================================================================
# Scelta pilota qualifica sprint
# ============================================================================


@transaction.atomic
def choose_sprint_quali_driver(*, player, qualifying, driver, slot):
    if slot not in {"sq1", "sq2", "sq3"}:
        raise ValidationError("Slot not valid")

    if (
        PlayerSprintQualifyingChoice.objects.filter(
            player=player, qualifying=qualifying, driver=driver
        )
        .exclude(selection_slot=slot)
        .exists()
    ):
        raise ValidationError("Driver is already taken in another slot")

    PlayerSprintQualifyingChoice.objects.update_or_create(
        player=player,
        qualifying=qualifying,
        selection_slot=slot,
        defaults={"driver": driver},
    )
    # The page saves one slot at a time: the notice stays until all are filled
    filled = PlayerSprintQualifyingChoice.objects.filter(
        player=player, qualifying=qualifying
    ).count()
    if filled == len(PlayerSprintQualifyingChoice.SELECTION_SLOTS):
        _clear_choice_notices(player=player, qualifying=qualifying)


# ============================================================================
# Scelta pilota qualifica regular (weekend non-sprint)
# ============================================================================


def get_used_regular_qualifying_drivers(
    *, player, season, exclude_qualifying=None
) -> dict:
    """
    Drivers already spent in the season's regular qualifyings, chosen or burned
    by a missed choice (#153): driver id -> event name of that weekend.
    """
    used = {}
    for model, field in (
        (PlayerQualifyingChoice, "driver"),
        (PlayerQualifyingPenalty, "burned_driver"),
    ):
        rows = model.objects.filter(
            player=player,
            qualifying__type="regular",
            qualifying__weekend__season=season,
            **{f"{field}__isnull": False},
        ).select_related("qualifying__weekend")
        if exclude_qualifying is not None:
            rows = rows.exclude(qualifying=exclude_qualifying)
        for row in rows:
            used[getattr(row, f"{field}_id")] = row.qualifying.weekend.event_name
    return used


def get_maxed_regular_qualifying_team_ids(used_driver_ids) -> set:
    """Teams already picked MAX_PICKS_PER_TEAM times; burned drivers count too (#153)."""
    picks = Counter(
        Driver.objects.filter(id__in=used_driver_ids).values_list("team_id", flat=True)
    )
    return {
        team_id
        for team_id, count in picks.items()
        if count >= rules.REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM
    }


@transaction.atomic
def apply_missed_qualifying_penalties(*, qualifying) -> list[PlayerQualifyingPenalty]:
    """
    Penalize the players with no choice for a regular qualifying in a non-sprint
    weekend (D.1.a.2, #153). The malus of the last grid position is charged here,
    once, as its own debit: it is not part of the Grand Prix choice, so the
    pupillo and the discounts never offset it. Charged in full, even below zero
    (#341): a penalty never triggers the last outbrake.

    From the (GRACE + 1)-th missed choice of the season the best classified
    driver still available to the player is burned: marked as used, no bonus.

    Needs the qualifying classification. Safe to run again: get_or_create.
    """
    weekend = qualifying.weekend
    if qualifying.type != "regular" or weekend.weekend_type != "regular":
        return []

    players = ChampionshipPlayer.objects.select_for_update().filter(
        championship__year=weekend.season
    ).exclude(
        id__in=PlayerQualifyingChoice.objects.filter(qualifying=qualifying).values(
            "player_id"
        )
    )
    classification = list(
        QualifyingResult.objects.filter(qualifying=qualifying, position__isnull=False)
        .order_by("position")
        .values_list("driver_id", "driver__team_id")
    )

    malus = bonuses.get_missed_regular_qualifying_bonus_rule()["credit_change"]
    penalties = []
    for player in players:
        missed = 1 + PlayerQualifyingPenalty.objects.filter(
            player=player,
            qualifying__weekend__season=weekend.season,
            qualifying__weekend__round_number__lt=weekend.round_number,
        ).count()

        burned_driver_id = None
        if missed > rules.MISSED_QUALIFYING_CHOICE_GRACE:
            # Available = the player could still choose it: not used, team not maxed
            used = get_used_regular_qualifying_drivers(
                player=player, season=weekend.season, exclude_qualifying=qualifying
            )
            maxed_team_ids = get_maxed_regular_qualifying_team_ids(used)
            burned_driver_id = next(
                (
                    driver_id
                    for driver_id, team_id in classification
                    if driver_id not in used and team_id not in maxed_team_ids
                ),
                None,
            )

        penalty, created = PlayerQualifyingPenalty.objects.get_or_create(
            player=player,
            qualifying=qualifying,
            defaults={
                "burned_driver_id": burned_driver_id,
                "credit_charged": malus,
            },
        )
        if created:
            player.available_credit -= penalty.credit_charged
            player.save(update_fields=["available_credit"])
        penalties.append(penalty)

    return penalties


@transaction.atomic
def choose_regular_quali_driver(*, player, qualifying, driver):
    used = get_used_regular_qualifying_drivers(
        player=player, season=qualifying.weekend.season, exclude_qualifying=qualifying
    )

    if driver.id in used:
        raise ValidationError("Driver already used in this season's Regular Qualifying")

    if driver.team_id in get_maxed_regular_qualifying_team_ids(used):
        raise ValidationError(
            f"Hai gia' scelto un pilota {driver.team.name} "
            f"{rules.REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM} volte in questa stagione."
        )

    PlayerQualifyingChoice.objects.update_or_create(
        player=player,
        qualifying=qualifying,
        defaults={"driver": driver},
    )
    _clear_choice_notices(player=player, qualifying=qualifying)


# ============================================================================
# Scelta multipla piloti qualifica regular (weekend sprint)
# ============================================================================


@transaction.atomic
def choose_regular_quali_multi_choices(*, player, qualifying, selections_by_slot):
    valid_slots = {"q1_pass", "q2_pass", "q3_top3"}

    invalid_slots = set(selections_by_slot.keys()) - valid_slots
    if invalid_slots:
        raise ValidationError("Invalid Slot")

    seen_driver_ids = set()
    rows_to_create = []

    for slot, drivers in selections_by_slot.items():
        for driver in drivers:
            if driver.id in seen_driver_ids:
                raise ValidationError("Driver already in another slot.")
            seen_driver_ids.add(driver.id)

            rows_to_create.append(
                PlayerQualifyingMultiChoice(
                    player=player,
                    qualifying=qualifying,
                    selection_slot=slot,
                    driver=driver,
                )
            )

    PlayerQualifyingMultiChoice.objects.filter(
        player=player,
        qualifying=qualifying,
    ).delete()

    PlayerQualifyingMultiChoice.objects.bulk_create(rows_to_create)
    _clear_choice_notices(player=player, qualifying=qualifying)

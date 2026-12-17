"""
Logica di calcolo bonus per qualifiche e gare.
Le costanti/tabelle sono definite in rules.py.
"""

from decimal import Decimal

from ..models import (
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingPenalty,
    PlayerSprintQualifyingChoice,
    QualifyingResult,
    RaceStartingGrid,
)
from . import rules


# ============================================================================
# Helper functions per le qualifiche multichoice (weekend sprint)
# ============================================================================


def _passed_q1(result: QualifyingResult) -> bool:
    """Verifica se il pilota ha passato la Q1."""
    return result.q2_time is not None or result.q3_time is not None


def _passed_q2(result: QualifyingResult) -> bool:
    """Verifica se il pilota ha passato la Q2."""
    return result.q3_time is not None


def _grid_by_driver_id(*, weekend, race_type) -> dict:
    """Starting grid rows of the weekend race, by driver id."""
    return {
        row.driver_id: row
        for row in RaceStartingGrid.objects.filter(
            race__weekend=weekend, race__type=race_type
        )
    }


def _slot_position(
    slot: str, choice_by_slot: dict, results_by_driver_id: dict
) -> int | None:
    driver_id = choice_by_slot.get(slot)
    result = results_by_driver_id.get(driver_id) if driver_id is not None else None
    return result.position if result is not None else None


# ============================================================================
# Bonus qualifiche sprint
# ============================================================================


def get_qualifying_sprint_bonus_rule(level: str) -> dict:
    """Restituisce i valori bonus per un livello multichoice."""
    return rules.SPRINT_BONUS_RULES.get(
        level,
        rules.SPRINT_BONUS_RULES["none"],
    ).copy()


def get_sprint_qualifying_bonus(*, player, qualifying=None) -> dict:
    """
    Calcola il bonus dalla scelta (sq1, sq2, sq3).
    Si applica solo ai weekend sprint per la gara sprint.
    """
    if qualifying is None:
        bonus = get_qualifying_sprint_bonus_rule("none")
        return {
            "level": "none",
            "credit_discount": bonus["credit_discount"],
            "points_modifier": bonus["points_modifier"],
            "sq1": False,
            "sq2": False,
            "sq3": False,
        }

    if not (qualifying.type == "sprint"):
        bonus = get_qualifying_sprint_bonus_rule("none")
        return {
            "level": "none",
            "credit_discount": bonus["credit_discount"],
            "points_modifier": bonus["points_modifier"],
            "sq1": False,
            "sq2": False,
            "sq3": False,
        }

    choice_by_slot = {
        choice.selection_slot: choice.driver_id
        for choice in (
            PlayerSprintQualifyingChoice.objects.filter(
                player=player, qualifying=qualifying
            ).select_related("driver")
        )
    }

    # The sprint race bonus follows the sprint starting grid, not the classification
    results_by_driver_id = _grid_by_driver_id(
        weekend=qualifying.weekend, race_type="sprint"
    )

    sq1_position = _slot_position("sq1", choice_by_slot, results_by_driver_id)
    sq2_position = _slot_position("sq2", choice_by_slot, results_by_driver_id)
    sq3_position = _slot_position("sq3", choice_by_slot, results_by_driver_id)

    cuts = rules.SPRINT_SHOOTOUT_CUTS
    # Cascade: SQ2 counts only with SQ1 hit, SQ3 only with SQ1 and SQ2 hit
    sq1_hit = sq1_position is not None and sq1_position > cuts["sq1"]
    sq2_hit = (
        sq1_hit
        and sq2_position is not None
        and cuts["sq2"] < sq2_position <= cuts["sq1"]
    )
    sq3_hit = (
        sq2_hit
        and sq3_position is not None
        and cuts["sq3"] < sq3_position <= cuts["sq2"]
    )

    if sq3_hit:
        level = "sq3_hit"
    elif sq2_hit:
        level = "sq2_hit"
    elif sq1_hit:
        level = "sq1_hit"
    elif choice_by_slot:
        level = "made"
    else:
        # Sprint Qualifying is optional: no pick, no bonus
        level = "none"

    bonus = get_qualifying_sprint_bonus_rule(level)
    return {
        "level": level,
        "credit_discount": bonus["credit_discount"],
        "points_modifier": bonus["points_modifier"],
        "sq1_hit": sq1_hit,
        "sq2_hit": sq2_hit,
        "sq3_hit": sq3_hit,
    }


# ============================================================================
# Bonus qualifiche multichoice (weekend sprint)
# ============================================================================


def get_qualifying_multichoice_bonus_rule(level: str) -> dict:
    """Restituisce i valori bonus per un livello multichoice."""
    return rules.QUALIFYING_MULTICHOICE_BONUS_RULES.get(
        level,
        rules.QUALIFYING_MULTICHOICE_BONUS_RULES["none"],
    ).copy()


def resolve_multichoice_level(
    *, choices_by_slot: dict, results_by_driver_id: dict, on_grid: bool = False
) -> str:
    """
    Livello raggiunto dalla scelta multichoice, a partire dai dati gia' caricati.

    Estratta da get_qualifying_multichoice_bonus() perche' la classifica
    qualifiche deve valutare molti giocatori insieme: caricando scelte e
    risultati in blocco si evita di rifare due query per ogni giocatore.
    I livelli sono a scaletta: q2_pass richiede q1_pass, q3_top3 richiede q2_pass.

    on_grid: results_by_driver_id holds starting grid rows (race bonus), so
    Q1/Q2 passes come from grid position thresholds instead of lap times.
    """
    if on_grid:
        passed_q1 = lambda row: row.position <= rules.GRID_Q1_PASS_MAX_POSITION
        passed_q2 = lambda row: row.position <= rules.GRID_Q2_PASS_MAX_POSITION
    else:
        passed_q1, passed_q2 = _passed_q1, _passed_q2

    q1_driver_ids = choices_by_slot.get("q1_pass", [])
    q2_driver_ids = choices_by_slot.get("q2_pass", [])
    q3_driver_ids = choices_by_slot.get("q3_top3", [])

    q1_pass_hit = len(q1_driver_ids) == rules.MULTI_CHOICE_SLOT_SIZES[
        "q1_pass"
    ] and all(
        results_by_driver_id.get(driver_id) is not None
        and passed_q1(results_by_driver_id[driver_id])
        for driver_id in q1_driver_ids
    )
    q2_pass_hit = (
        q1_pass_hit
        and len(q2_driver_ids) == rules.MULTI_CHOICE_SLOT_SIZES["q2_pass"]
        and all(
            results_by_driver_id.get(driver_id) is not None
            and passed_q2(results_by_driver_id[driver_id])
            for driver_id in q2_driver_ids
        )
    )

    top_three_driver_ids = {
        result.driver_id
        for result in results_by_driver_id.values()
        if result.position in {1, 2, 3}
    }
    q3_top3_hit = (
        q2_pass_hit
        and len(q3_driver_ids) == rules.MULTI_CHOICE_SLOT_SIZES["q3_top3"]
        and set(q3_driver_ids) == top_three_driver_ids
    )

    if q3_top3_hit:
        return "q3_top3"
    if q2_pass_hit:
        return "q2_pass"
    if q1_pass_hit:
        return "q1_pass"
    return "none"


def get_qualifying_multichoice_bonus(*, player, qualifying=None) -> dict:
    """
    Calcola il bonus dalla scelta multichoice (q1_pass, q2_pass, q3_top3).
    Si applica solo ai weekend sprint per la qualifica regular.
    """
    if qualifying is None:
        bonus = get_qualifying_multichoice_bonus_rule("none")
        return {
            "level": "none",
            "credit_discount": bonus["credit_discount"],
            "points_multiplier": bonus["points_multiplier"],
            "q1_pass_hit": False,
            "q2_pass_hit": False,
            "q3_top3_hit": False,
        }

    # Multichoice bonus solo per qualifiche regular in weekend sprint
    if not (
        qualifying.type == "regular" and qualifying.weekend.weekend_type == "sprint"
    ):
        bonus = get_qualifying_multichoice_bonus_rule("none")
        return {
            "level": "none",
            "credit_discount": bonus["credit_discount"],
            "points_multiplier": bonus["points_multiplier"],
            "q1_pass_hit": False,
            "q2_pass_hit": False,
            "q3_top3_hit": False,
        }

    choices_by_slot = {slot: [] for slot in rules.VALID_MULTI_CHOICE_SLOTS}
    for choice in PlayerQualifyingMultiChoice.objects.filter(
        player=player, qualifying=qualifying
    ).select_related("driver"):
        choices_by_slot.setdefault(choice.selection_slot, []).append(choice.driver_id)

    # The race bonus (like the qualifying points) follows the Grand Prix
    # starting grid, penalties included
    level = resolve_multichoice_level(
        choices_by_slot=choices_by_slot,
        results_by_driver_id=_grid_by_driver_id(
            weekend=qualifying.weekend, race_type="regular"
        ),
        on_grid=True,
    )

    bonus = get_qualifying_multichoice_bonus_rule(level)
    return {
        "level": level,
        "credit_discount": bonus["credit_discount"],
        "points_multiplier": bonus["points_multiplier"],
        # I flag restano a scaletta: il livello raggiunto implica i precedenti
        "q1_pass_hit": level in {"q1_pass", "q2_pass", "q3_top3"},
        "q2_pass_hit": level in {"q2_pass", "q3_top3"},
        "q3_top3_hit": level == "q3_top3",
    }


# ============================================================================
# Bonus qualifiche regular (weekend non-sprint)
# ============================================================================


def get_regular_qualifying_bonus_rule(position: int) -> dict:
    """Restituisce i valori bonus per una posizione in qualifica regular."""
    default = {
        "credit_change": 0,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    }
    return rules.REGULAR_QUALIFYING_BONUS_BY_POSITION.get(position, default).copy()


def get_missed_regular_qualifying_bonus_rule() -> dict:
    """Missed choice: the bonus of the last grid position, read from the table (#153)."""
    return get_regular_qualifying_bonus_rule(
        max(rules.REGULAR_QUALIFYING_BONUS_BY_POSITION)
    )


def get_regular_qualifying_choice_bonus(*, player, qualifying) -> dict:
    """
    Calcola il bonus per la scelta qualifica regular (weekend non-sprint).
    Based on the starting grid position of the driver chosen by the player.

    Per i weekend sprint si usa invece get_qualifying_multichoice_bonus().
    """
    default_result = {
        "credit_change": 0,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
        "driver": None,
        "position": None,
        "missed": False,
        "penalty_credit": 0,
    }

    if qualifying is None:
        return default_result

    # Trova la scelta del giocatore
    choice = (
        PlayerQualifyingChoice.objects.filter(player=player, qualifying=qualifying)
        .select_related("driver")
        .first()
    )

    if choice is None:
        penalty = PlayerQualifyingPenalty.objects.filter(
            player=player, qualifying=qualifying
        ).first()
        if penalty is not None:
            # Last-position bonus, but its malus was already charged on its own
            # right after the qualifying (penalty_credit): no change on the GP cost
            return {
                **default_result,
                **get_missed_regular_qualifying_bonus_rule(),
                "credit_change": 0,
                "missed": True,
                "penalty_credit": penalty.credit_charged,
            }
        return default_result

    # Race bonus and qualifying points follow the Grand Prix starting grid
    # position of the chosen driver
    result = RaceStartingGrid.objects.filter(
        race__weekend=qualifying.weekend, race__type="regular", driver=choice.driver
    ).first()

    if result is None or result.position is None:
        return {
            **default_result,
            "driver": choice.driver,
        }

    bonus = get_regular_qualifying_bonus_rule(result.position)
    return {
        **default_result,
        "credit_change": bonus["credit_change"],
        "qualifying_points": bonus["qualifying_points"],
        "points_multiplier": bonus["points_multiplier"],
        "driver": choice.driver,
        "position": result.position,
    }


# ============================================================================
# Bonus gara sprint (aggiunta ai punti, non moltiplicatore)
# ============================================================================


def get_sprint_race_bonus(*, player, race) -> dict:
    """
    Bonus per la gara sprint, dalla scelta in sprint qualifying (sq1/sq2/sq3).
    points_modifier: punti aggiunti (additivi) al punteggio FIA.
    """
    qualifying = race.weekend.qualifyings.filter(type="sprint").first()
    sprint_bonus = get_sprint_qualifying_bonus(player=player, qualifying=qualifying)
    return {
        "level": sprint_bonus["level"],
        "credit_discount": sprint_bonus["credit_discount"],
        "points_modifier": sprint_bonus["points_modifier"],
    }


# ============================================================================
# Bonus gara (unisce la logica per weekend sprint e regular)
# ============================================================================


def get_race_bonus(*, player, race) -> dict:
    """
    Restituisce il bonus per la gara.
    - Weekend sprint: bonus da multichoice (q1_pass, q2_pass, q3_top3)
    - Weekend regular: bonus da scelta singola pilota (PlayerQualifyingChoice)

    credit_change: positivo = malus (costo aumenta), negativo = sconto (costo diminuisce)

    No qualifying points (∂) here: they are saved per player when the grid
    is imported (player_scoring.compute_player_qualifying_points, #166).
    """
    qualifying = race.weekend.qualifyings.filter(type="regular").first()

    if race.weekend.weekend_type == "sprint":
        # Weekend sprint: il bonus viene dalla qualifica multichoice
        multichoice_bonus = get_qualifying_multichoice_bonus(
            player=player,
            qualifying=qualifying,
        )
        # credit_discount del multichoice è uno sconto (positivo = sconto)
        # Lo convertiamo in credit_change (negativo = sconto)
        return {
            "level": multichoice_bonus["level"],
            "credit_change": -multichoice_bonus[
                "credit_discount"
            ],  # sconto → credit_change negativo
            "points_multiplier": multichoice_bonus["points_multiplier"],
            "driver": None,
            "position": None,
            "missed": False,
            "penalty_credit": 0,
        }
    else:
        # Weekend regular: il bonus viene dalla scelta singola del pilota
        bonus = get_regular_qualifying_choice_bonus(
            player=player,
            qualifying=qualifying,
        )
        return {
            "level": f"p{bonus['position']}" if bonus["position"] else "none",
            "credit_change": bonus[
                "credit_change"
            ],  # positivo = malus, negativo = sconto
            "points_multiplier": bonus["points_multiplier"],
            "driver": bonus["driver"],
            "position": bonus["position"],
            "missed": bonus["missed"],
            "penalty_credit": bonus["penalty_credit"],
        }


def get_regular_qualifying_bonus(*, player, qualifying) -> dict:
    """Alias per get_regular_qualifying_choice_bonus (retrocompatibilità)."""
    return get_regular_qualifying_choice_bonus(
        player=player,
        qualifying=qualifying,
    )


# ============================================================================
# Applicazione credit_change ai costi
# ============================================================================


def apply_race_credit_change(*, costs_by_driver_id: dict, credit_change: int) -> dict:
    """
    Applica il credit_change ai costi dei piloti.
    - credit_change positivo = malus (aumenta il costo totale)
    - credit_change negativo = sconto (riduce il costo totale)

    Lo sconto viene applicato partendo dal pilota più costoso.
    Il malus viene distribuito equamente tra i piloti.
    """
    adjusted_costs = dict(costs_by_driver_id)

    if credit_change < 0:
        # Sconto: riduce i costi partendo dal più costoso
        remaining_discount = min(abs(credit_change), sum(adjusted_costs.values()))

        for driver_id, current_cost in sorted(
            adjusted_costs.items(),
            key=lambda item: (-item[1], item[0]),
        ):
            if remaining_discount <= 0:
                break

            applied_discount = min(current_cost, remaining_discount)
            adjusted_costs[driver_id] = current_cost - applied_discount
            remaining_discount -= applied_discount

    elif credit_change > 0:
        # Malus: aumenta il costo totale, distribuito equamente
        num_drivers = len(adjusted_costs)
        if num_drivers > 0:
            malus_per_driver = credit_change // num_drivers
            remainder = credit_change % num_drivers

            for i, driver_id in enumerate(adjusted_costs.keys()):
                extra = 1 if i < remainder else 0
                adjusted_costs[driver_id] += malus_per_driver + extra

    return adjusted_costs

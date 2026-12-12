"""Regolamento del gioco letto dalle tabelle di services/rules.py (#81).

È la stessa sorgente usata dal calcolo dei punti e dei costi: le tabelle mostrate
non possono divergere dal gioco vero. Lo usa la pagina pubblica del regolamento;
prima stava nella scheda Info di ogni campionato (#230).
"""

from ..services import rules

# Valori del regolamento che services/rules.py non ha ancora: restano qui, in un
# punto solo per regolamento e domande frequenti, finché il backend non li
# aggiunge (penalità del GP, C.3: #154; grazia della qualifica del sabato,
# D.1.a.2: #153).
PENALTY_POINTS_STEP = 5
PENALTY_FREE_MISSES = 2
QUALIFYING_GRACE_MISSES = 2

# Etichette leggibili dei livelli bonus, per le tabelle del regolamento.
_SLOTS = rules.MULTI_CHOICE_SLOT_SIZES
_MULTICHOICE_LEVEL_LABELS = {
    "q1_pass": f"Tutti e {_SLOTS['q1_pass']} i piloti indicati passano il Q1",
    "q2_pass": f"…e tutti e {_SLOTS['q2_pass']} quelli del secondo slot passano il Q2",
    "q3_top3": f"…e la top {_SLOTS['q3_top3']} del Q3 è indovinata in pieno",
}
# Shootout a cascata: ogni turno indovinato sblocca il successivo (#197).
_CUTS = rules.SPRINT_SHOOTOUT_CUTS
_SHOOTOUT_LEVEL_LABELS = {
    "made": "Pronostico inserito, SQ1 non indovinato",
    "sq1_hit": f"SQ1 indovinato: il pilota resta fuori dai primi {_CUTS['sq1']}",
    "sq2_hit": f"…e SQ2: il pilota resta fuori dai primi {_CUTS['sq2']}",
    "sq3_hit": f"…e SQ3: il pilota resta fuori dai primi {_CUTS['sq3']}",
}
# Posizioni nella griglia della Sprint con cui ogni turno è indovinato (#381):
# la stessa dicitura nella scelta, nei risultati e in Le mie scelte.
SHOOTOUT_POSITIONS = {
    "sq1": f"P{_CUTS['sq1'] + 1} o oltre",
    "sq2": f"P{_CUTS['sq2'] + 1}–P{_CUTS['sq1']}",
    "sq3": f"P{_CUTS['sq3'] + 1}–P{_CUTS['sq2']}",
}


def rulebook():
    """Tabelle e valori del regolamento, pronti per il template."""
    grid_costs = [
        {
            "position": position,
            "regular": cost,
            "sprint": rules.SPRINT_RACE_COST_BY_GRID_POSITION.get(position, 0),
            "standings_extra": rules.COST_BY_STANDINGS_POSITION.get(position),
        }
        for position, cost in sorted(rules.REGULAR_RACE_COST_BY_GRID_POSITION.items())
        # Oltre una certa casella il costo è zero ovunque: righe inutili da mostrare.
        if cost or rules.SPRINT_RACE_COST_BY_GRID_POSITION.get(position, 0)
    ]
    return {
        "regular_qualifying": [
            {"position": position, **values}
            for position, values in sorted(
                rules.REGULAR_QUALIFYING_BONUS_BY_POSITION.items()
            )
        ],
        "multichoice": [
            {
                "label": _MULTICHOICE_LEVEL_LABELS[level],
                **rules.QUALIFYING_MULTICHOICE_BONUS_RULES[level],
            }
            for level in ("q1_pass", "q2_pass", "q3_top3")
        ],
        "shootout": [
            {"label": _SHOOTOUT_LEVEL_LABELS[level], **rules.SPRINT_BONUS_RULES[level]}
            for level in ("made", "sq1_hit", "sq2_hit", "sq3_hit")
        ],
        "grid_costs": grid_costs,
        # Prima casella in cui il pilota non costa nulla, né nel GP né nella Sprint.
        "free_from_position": grid_costs[-1]["position"] + 1 if grid_costs else 1,
        "starting_credit": rules.STARTING_CREDIT,
        "cancelled_gp_credit": rules.CANCELLED_GP_CREDIT,
        # Positive: the templates write it as −{{ last_outbrake_limit }} (#341)
        "last_outbrake_limit": -rules.MIN_CREDIT,
        "pupillo_step": rules.PUPILLO_DISCOUNT_STEP,
        "pupillo_max": rules.PUPILLO_MAX_DISCOUNT,
        "max_picks_per_team": rules.REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM,
        "magata_points": rules.MAGATA_POINTS,
        "sucata_points": rules.SUCATA_POINTS,
        "multi_choice_slot_sizes": rules.MULTI_CHOICE_SLOT_SIZES,
        "grid_q1_pass_max_position": rules.GRID_Q1_PASS_MAX_POSITION,
        "grid_q2_pass_max_position": rules.GRID_Q2_PASS_MAX_POSITION,
        "shootout_cuts": rules.SPRINT_SHOOTOUT_CUTS,
        "shootout_positions": SHOOTOUT_POSITIONS,
        "penalty_points_step": PENALTY_POINTS_STEP,
        "penalty_first_points_miss": PENALTY_FREE_MISSES + 1,
        "penalty_examples": [PENALTY_POINTS_STEP * n for n in (1, 2, 3)],
        "qualifying_grace": QUALIFYING_GRACE_MISSES,
        "qualifying_burn_from": QUALIFYING_GRACE_MISSES + 1,
        # Malus della qualifica non scelta: come l'ultimo classificato (#153).
        "qualifying_last": max(rules.REGULAR_QUALIFYING_BONUS_BY_POSITION.items())[1],
    }

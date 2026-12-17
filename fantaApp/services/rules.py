"""
Costanti e tabelle di gioco per FantaF1.
Questo file contiene SOLO le costanti - la logica di calcolo è in bonuses.py e costs.py.
"""

from datetime import timedelta
from decimal import Decimal


# ============================================================================
# Costi per posizione in griglia - Sprint Race
# ============================================================================

SPRINT_RACE_COST_BY_GRID_POSITION = {
    1: 60,
    2: 50,
    3: 40,
    4: 35,
    5: 30,
    6: 25,
    7: 20,
    8: 15,
    9: 0,
    10: 0,
    11: 0,
    12: 0,
    13: 0,
    14: 0,
    15: 0,
    16: 0,
    17: 0,
    18: 0,
    19: 0,
    20: 0,
    21: 0,
    22: 0,
}


# ============================================================================
# Costi per posizione in griglia - Regular Race (Grand Prix)
# ============================================================================

REGULAR_RACE_COST_BY_GRID_POSITION = {
    1: 140,
    2: 110,
    3: 90,
    4: 80,
    5: 70,
    6: 50,
    7: 40,
    8: 30,
    9: 20,
    10: 10,
    11: 0,
    12: 0,
    13: 0,
    14: 0,
    15: 0,
    16: 0,
    17: 0,
    18: 0,
    19: 0,
    20: 0,
    21: 0,
    22: 0,
}


# ============================================================================
# Costi aggiuntivi per posizione in classifica piloti
# ============================================================================

COST_BY_STANDINGS_POSITION = {
    1: 30,
    2: 25,
    3: 20,
    4: 15,
    5: 10,
    6: 5,
}


# ============================================================================
# Sconto pupillo
# ============================================================================

PUPILLO_DISCOUNT_STEP = 5
PUPILLO_MAX_DISCOUNT = 20


# ============================================================================
# Bonus multichoice (weekend sprint - qualifica regular)
# Si applica alla gara regular del weekend sprint
# qualifying_points: punti per la classifica qualifiche. I livelli sono a
# scaletta (q2_pass include q1_pass, q3_top3 include entrambi): vale il
# punteggio del livello raggiunto, non la somma.
# ============================================================================

QUALIFYING_MULTICHOICE_BONUS_RULES = {
    "none": {
        "credit_discount": 0,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    "q1_pass": {
        "credit_discount": 10,
        "qualifying_points": 100,
        "points_multiplier": Decimal("1"),
    },
    "q2_pass": {
        "credit_discount": 30,
        "qualifying_points": 500,
        "points_multiplier": Decimal("1.2"),
    },
    "q3_top3": {
        "credit_discount": 50,
        "qualifying_points": 1500,
        "points_multiplier": Decimal("2"),
    },
}

VALID_MULTI_CHOICE_SLOTS = ("q1_pass", "q2_pass", "q3_top3")
MULTI_CHOICE_SLOT_SIZES = {
    "q1_pass": 6,
    "q2_pass": 5,
    "q3_top3": 3,
}

# Race bonus on the starting grid: a pick "passes" Q1/Q2 when it starts
# within these positions (22 drivers: Q1 and Q2 knock out 6 each)
GRID_Q1_PASS_MAX_POSITION = 16
GRID_Q2_PASS_MAX_POSITION = 10

# Sprint Qualifying (Friday shootout, 22 drivers): each pick must NOT pass the
# cut of its session. SQ1 hit = out of the top 16 (P17-P22), SQ2 = out of the
# top 10 (P11-P16), SQ3 = out of the top 5 (P6-P10).
SPRINT_SHOOTOUT_CUTS = {"sq1": 16, "sq2": 10, "sq3": 5}

# ============================================================================
# Sprint bonus (sprint weekend - Sprint Qualifying)
# Applies to the Sprint race. Levels are a cascade: each one needs the previous.
# ============================================================================

SPRINT_BONUS_RULES = {
    "none": {"credit_discount": 0, "points_modifier": 0},
    "made": {
        "credit_discount": 10,
        "points_modifier": 0,
    },
    "sq1_hit": {
        "credit_discount": 20,
        "points_modifier": 0,
    },
    "sq2_hit": {
        "credit_discount": 20,
        "points_modifier": 1,
    },
    "sq3_hit": {
        "credit_discount": 20,
        "points_modifier": 2,
    },
}


# ============================================================================
# Bonus qualifica regular (weekend non-sprint)
# Si applica alla gara regular del weekend non-sprint
# credit_change: positivo = malus (costo aumenta), negativo = sconto (costo diminuisce)
# qualifying_points: punti guadagnati dalla scelta qualifica
# points_multiplier: moltiplicatore punti gara
# ============================================================================

REGULAR_QUALIFYING_BONUS_BY_POSITION = {
    22: {
        "credit_change": 30,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    21: {
        "credit_change": 20,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    20: {
        "credit_change": 20,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    19: {
        "credit_change": 15,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    18: {
        "credit_change": 10,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    17: {
        "credit_change": 10,
        "qualifying_points": 0,
        "points_multiplier": Decimal("1"),
    },
    16: {
        "credit_change": 0,
        "qualifying_points": 10,
        "points_multiplier": Decimal("1"),
    },
    15: {
        "credit_change": 0,
        "qualifying_points": 20,
        "points_multiplier": Decimal("1"),
    },
    14: {
        "credit_change": -5,
        "qualifying_points": 30,
        "points_multiplier": Decimal("1"),
    },
    13: {
        "credit_change": -5,
        "qualifying_points": 40,
        "points_multiplier": Decimal("1"),
    },
    12: {
        "credit_change": -10,
        "qualifying_points": 60,
        "points_multiplier": Decimal("1"),
    },
    11: {
        "credit_change": -10,
        "qualifying_points": 80,
        "points_multiplier": Decimal("1"),
    },
    10: {
        "credit_change": -15,
        "qualifying_points": 100,
        "points_multiplier": Decimal("1"),
    },
    9: {
        "credit_change": -15,
        "qualifying_points": 200,
        "points_multiplier": Decimal("1"),
    },
    8: {
        "credit_change": -20,
        "qualifying_points": 300,
        "points_multiplier": Decimal("1"),
    },
    7: {
        "credit_change": -20,
        "qualifying_points": 400,
        "points_multiplier": Decimal("1.1"),
    },
    6: {
        "credit_change": -25,
        "qualifying_points": 500,
        "points_multiplier": Decimal("1.2"),
    },
    5: {
        "credit_change": -20,
        "qualifying_points": 600,
        "points_multiplier": Decimal("1.3"),
    },
    4: {
        "credit_change": -15,
        "qualifying_points": 700,
        "points_multiplier": Decimal("1.4"),
    },
    3: {
        "credit_change": -10,
        "qualifying_points": 800,
        "points_multiplier": Decimal("1.5"),
    },
    2: {
        "credit_change": -5,
        "qualifying_points": 900,
        "points_multiplier": Decimal("1.7"),
    },
    1: {
        "credit_change": 0,
        "qualifying_points": 1000,
        "points_multiplier": Decimal("2"),
    },
}

# ============================================================================
# Missed regular qualifying choice (D.1.a.2, #153)
# Always the malus of the last grid position in REGULAR_QUALIFYING_BONUS_BY_POSITION;
# after GRACE missed choices of the season, also a burned driver
# ============================================================================

MISSED_QUALIFYING_CHOICE_GRACE = 2

# ============================================================================
# Limite scelte stesso team (qualifica regular)
# ============================================================================

REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM = 2

# ============================================================================
# Missed Grand Prix choice penalty (C.3, #154)
# From the (GRACE + 1)-th missed choice of the season: -STEP x (n - GRACE) points
# ============================================================================

MISSED_GP_CHOICE_GRACE = 2
MISSED_GP_CHOICE_POINTS_STEP = 5

# ============================================================================
# Magate and sucate (C.2, E.2, #167, #258): Grand Prix only, limits included,
# penalized Grand Prix included. Tie-breakers of the season standings (#168).
# ============================================================================

MAGATA_POINTS = 43
SUCATA_POINTS = 5

# ============================================================================
# Championship enrollment window (#148)
# Joining (and sending a join request) closes this long before the first
# qualifying of the season; managers can still approve pending requests
# until FP1 of the first weekend.
# ============================================================================

ENROLLMENT_CLOSES_BEFORE = timedelta(days=7)

# ============================================================================
# Season budget (G, #161, #341)
# Every player starts with STARTING_CREDIT; each cancelled Grand Prix takes
# CANCELLED_GP_CREDIT from the credits still available (even below zero),
# given back if the Grand Prix is recovered.
# Once per season a choice may take the balance below zero, down to
# MIN_CREDIT (the last outbrake); after it no choice may go below zero.
# ============================================================================

STARTING_CREDIT = 2000
CANCELLED_GP_CREDIT = 85
MIN_CREDIT = -30

"""
Order of the standings with the rulebook tie-breakers: general and league
(E.2, #168), Sprint championship (D.3, #169), qualifying (E.3, #169).
"""

from django.db.models import Count, Q, Sum
from django.utils import timezone

from ..models import (
    PlayerQualifyingResult,
    PlayerRaceResult,
    PlayerSprintQualifyingChoice,
)
from . import rules


def rank_season_players(players) -> list[tuple]:
    """
    Order the players of the general or league standings. With the same
    points, in order of importance (E.2):
    1. more qualifying points (∂, D.1.d);
    2. fewer sucate (penalized Grand Prix included);
    3. more magate;
    4. more credits left;
    5. earlier enrollment.

    Two queries whatever the number of players.

    Returns:
        [(player, stats)] in standings order. stats: qualifying_points, sucate,
        magate, plus races_scored and spent for the standings columns.
    """
    players = list(players)
    player_ids = [player.id for player in players]

    race_stats = {
        row["player_id"]: row
        for row in PlayerRaceResult.objects.filter(player_id__in=player_ids)
        .values("player_id")
        .annotate(
            races_scored=Count("id"),
            spent=Sum("credit_spent"),
            # Grand Prix only, never the Sprint (C.2, #258)
            magate=Count(
                "id",
                filter=Q(race__type="regular", total_points__gte=rules.MAGATA_POINTS),
            ),
            sucate=Count(
                "id",
                filter=Q(race__type="regular", total_points__lte=rules.SUCATA_POINTS),
            ),
        )
    }
    qualifying_points = dict(
        PlayerQualifyingResult.objects.filter(player_id__in=player_ids)
        .values("player_id")
        .annotate(total=Sum("qualifying_points"))
        .values_list("player_id", "total")
    )

    ranked = []
    for player in players:
        row = race_stats.get(player.id) or {}
        stats = {
            "qualifying_points": qualifying_points.get(player.id) or 0,
            "sucate": row.get("sucate") or 0,
            "magate": row.get("magate") or 0,
            "races_scored": row.get("races_scored") or 0,
            "spent": row.get("spent") or 0,
        }
        ranked.append((player, stats))

    ranked.sort(
        key=lambda item: (
            -item[0].total_score,
            -item[1]["qualifying_points"],
            *_season_tie_breakers(*item),
        )
    )
    return ranked


def _season_tie_breakers(player, stats) -> tuple:
    """E.2 tie-breakers after the qualifying points: fewer sucate, more
    magate, more credits left, earlier enrollment."""
    return (
        stats["sucate"],
        -stats["magate"],
        -player.available_credit,
        player.joined_at,
        player.id,  # same enrollment instant: the first saved wins
    )


def rank_qualifying_players(players) -> list[tuple]:
    """
    Order the players of the qualifying standings (E.3) by qualifying points.
    The rulebook gives no tie-breakers here: the general ones after the
    qualifying points apply (project decision, #169).

    Returns:
        [(player, stats)] like rank_season_players.
    """
    ranked = rank_season_players(players)
    ranked.sort(
        key=lambda item: (-item[1]["qualifying_points"], *_season_tie_breakers(*item))
    )
    return ranked


def rank_sprint_players(players) -> list[tuple]:
    """
    Order the players of the Sprint championship. With the same Sprint points,
    in order of importance (D.3):
    1. more Sprint race choices;
    2. more Sprint Qualifying choices;
    3. more Sprint Qualifying bonus points;
    4. fewer credits spent in the Sprint races (net of the discounts);
    5. more credits left (general standings);
    6. earlier enrollment.

    Only events already started count: Sprint races with a result, Sprint
    Qualifyings already under way. A choice for a future weekend, still
    editable, does not move the standings. Two queries whatever the number of
    players.

    Returns:
        [(player, stats)] in standings order. stats: points, fia_points,
        bonus, races (Sprint race choices), sprint_qualifying_choices, spent.
    """
    players = list(players)
    player_ids = [player.id for player in players]

    # A Sprint result exists only for a player who chose: races = choices
    race_stats = {
        row["player_id"]: row
        for row in PlayerRaceResult.objects.filter(
            player_id__in=player_ids, race__type="sprint"
        )
        .values("player_id")
        .annotate(
            points=Sum("total_points"),
            fia_points=Sum("fia_points"),
            bonus=Sum("point_modifier"),
            races=Count("id"),
            spent=Sum("credit_spent"),
        )
    }
    # One choice per Sprint Qualifying, whatever its SQ1/SQ2/SQ3 rows
    sprint_qualifying_choices = dict(
        PlayerSprintQualifyingChoice.objects.filter(
            player_id__in=player_ids,
            qualifying__type="sprint",
            qualifying__weekend__sprint_qualifying_start__lte=timezone.now(),
        )
        .values("player_id")
        .annotate(total=Count("qualifying", distinct=True))
        .values_list("player_id", "total")
    )

    ranked = []
    for player in players:
        row = race_stats.get(player.id) or {}
        stats = {
            "points": row.get("points") or 0,
            "fia_points": row.get("fia_points") or 0,
            "bonus": row.get("bonus") or 0,
            "races": row.get("races") or 0,
            "sprint_qualifying_choices": sprint_qualifying_choices.get(player.id) or 0,
            "spent": row.get("spent") or 0,
        }
        ranked.append((player, stats))

    ranked.sort(
        key=lambda item: (
            -item[1]["points"],
            -item[1]["races"],
            -item[1]["sprint_qualifying_choices"],
            -item[1]["bonus"],
            item[1]["spent"],
            -item[0].available_credit,
            item[0].joined_at,
            item[0].id,  # same enrollment instant: the first saved wins
        )
    )
    return ranked

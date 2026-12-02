"""
Order of the season standings, general and league (rulebook E.2, #168).
"""

from django.db.models import Count, Q, Sum

from ..models import PlayerQualifyingResult, PlayerRaceResult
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
            item[1]["sucate"],
            -item[1]["magate"],
            -item[0].available_credit,
            item[0].joined_at,
            item[0].id,  # same enrollment instant: the first saved wins
        )
    )
    return ranked

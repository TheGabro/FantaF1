from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    Driver,
    EventProcessingStatus,
    League,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingResult,
    PlayerRaceChoice,
    PlayerRaceResult,
    Qualifying,
    QualifyingResult,
    Race,
    RaceResult,
    RaceStartingGrid,
    Status,
    Team,
    Weekend,
)
from fantaApp.services import bonuses, player_scoring
from fantaApp.views import dashboard


class PlayerScoringTests(TestCase):
    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Suzuka",
            country="Japan",
            location="Suzuka",
            api_id="circuit-suzuka",
        )
        self.team = Team.objects.create(
            name="Scoring Team",
            short_name="SCR",
            api_id="team-scoring",
            nationality="Japanese",
        )

        self.weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Scoring GP",
            round_number=9,
            season=2026,
            weekend_type="regular",
            qualifying_start=timezone.now() - timedelta(days=2),
            race_start=timezone.now() - timedelta(days=1),
        )
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        self.race = Race.objects.create(weekend=self.weekend, type="regular")

        self.second_weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Scoring GP 2",
            round_number=10,
            season=2026,
            weekend_type="regular",
            qualifying_start=timezone.now() - timedelta(days=2),
            race_start=timezone.now() - timedelta(days=1),
        )
        self.second_qualifying = Qualifying.objects.create(
            weekend=self.second_weekend, type="regular"
        )
        self.second_race = Race.objects.create(
            weekend=self.second_weekend, type="regular"
        )

        self.driver_1 = self._create_driver(
            api_id="score-drv-1", number=51, short_name="SC1"
        )
        self.driver_2 = self._create_driver(
            api_id="score-drv-2", number=52, short_name="SC2"
        )

        self.user_a = get_user_model().objects.create_user(
            username="scoring-a",
            email="scoring-a@example.com",
            password="password123",
        )
        self.championship_a = Championship.objects.create(
            name="Scoring Cup A", year=2026
        )
        self.league_a = League.objects.create(
            championship=self.championship_a, name="League A"
        )
        ChampionshipManager.objects.create(
            user=self.user_a, championship=self.championship_a
        )
        self.player_a = ChampionshipPlayer.objects.create(
            user=self.user_a,
            championship=self.championship_a,
            league=self.league_a,
            player_name="Scoring Player A",
            available_credit=1000,
        )

        self.user_b = get_user_model().objects.create_user(
            username="scoring-b",
            email="scoring-b@example.com",
            password="password123",
        )
        self.championship_b = Championship.objects.create(
            name="Scoring Cup B", year=2026
        )
        self.league_b = League.objects.create(
            championship=self.championship_b, name="League B"
        )
        ChampionshipManager.objects.create(
            user=self.user_b, championship=self.championship_b
        )
        self.player_b = ChampionshipPlayer.objects.create(
            user=self.user_b,
            championship=self.championship_b,
            league=self.league_b,
            player_name="Scoring Player B",
            available_credit=1000,
        )

    def _create_driver(self, *, api_id, number, short_name):
        return Driver.objects.create(
            first_name=f"Driver{number}",
            last_name="Scoring",
            number=number,
            short_name=short_name,
            team=self.team,
            season=2026,
            api_id=api_id,
        )

    def _create_race_result(
        self, *, race, driver, position, points, starting_grid=None
    ):
        return RaceResult.objects.create(
            race=race,
            driver=driver,
            position=position,
            status="Finished",
            starting_grid=starting_grid if starting_grid is not None else position,
            points=points,
        )

    def test_compute_race_points_raises_when_player_has_no_choices(self):
        with self.assertRaises(ValueError):
            player_scoring.compute_race_points(player=self.player_a, race=self.race)

    def test_compute_race_points_sums_official_points_of_chosen_drivers(self):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        self._create_race_result(
            race=self.race, driver=self.driver_2, position=3, points=15
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_2, spent_amount=60
        )

        result = player_scoring.compute_race_points(
            player=self.player_a, race=self.race
        )

        self.assertEqual(result.fia_points, 40)
        self.assertEqual(result.credit_spent, 160)
        self.assertEqual(result.point_multiplier, 1.0)
        self.assertEqual(result.total_points, 40.0)

    def test_compute_race_points_ignores_driver_without_race_result(self):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        # driver_2 e' stato scelto ma non ha ancora un RaceResult importato (es. DNS non ancora inserito)
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_2, spent_amount=60
        )

        result = player_scoring.compute_race_points(
            player=self.player_a, race=self.race
        )

        self.assertEqual(result.fia_points, 25)

    def test_compute_race_points_applies_qualifying_multiplier(self):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        QualifyingResult.objects.create(
            qualifying=self.qualifying, driver=self.driver_1, position=1
        )
        # Grid penalty: P1 in qualifying, P3 on the grid
        RaceStartingGrid.objects.create(race=self.race, driver=self.driver_1, position=3)
        PlayerQualifyingChoice.objects.create(
            player=self.player_a, qualifying=self.qualifying, driver=self.driver_1
        )

        result = player_scoring.compute_race_points(
            player=self.player_a, race=self.race
        )

        # The multiplier follows the grid: P3 -> x1.5 (rules.py), not P1 -> x2
        self.assertEqual(result.point_multiplier, 1.5)
        self.assertEqual(result.total_points, 37.5)

    def test_compute_race_points_upserts_existing_result(self):
        race_result = self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )

        player_scoring.compute_race_points(player=self.player_a, race=self.race)
        self.assertEqual(
            PlayerRaceResult.objects.filter(
                player=self.player_a, race=self.race
            ).count(),
            1,
        )

        race_result.points = 18
        race_result.save(update_fields=["points"])
        player_scoring.compute_race_points(player=self.player_a, race=self.race)

        self.assertEqual(
            PlayerRaceResult.objects.filter(
                player=self.player_a, race=self.race
            ).count(),
            1,
        )
        updated_result = PlayerRaceResult.objects.get(
            player=self.player_a, race=self.race
        )
        self.assertEqual(updated_result.fia_points, 18)

    def test_compute_player_score_per_race_penalizes_players_without_choices(self):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        # player_b non ha fatto scelte per questa gara

        stats = player_scoring.compute_player_score_per_race(race=self.race)

        self.assertEqual(stats["players_updated"], 1)
        self.assertEqual(stats["players_penalized"], 1)
        self.assertEqual(stats["errors"], [])
        self.player_a.refresh_from_db()
        self.player_b.refresh_from_db()
        self.assertEqual(self.player_a.total_score, 25)
        self.assertEqual(self.player_b.total_score, 0)
        # Nobody chose in championship B: first missed choice, no credits charged
        result = PlayerRaceResult.objects.get(player=self.player_b, race=self.race)
        self.assertTrue(result.missed_choice)
        self.assertEqual(result.credit_spent, 0)
        self.assertEqual(self.player_b.available_credit, 1000)

    def test_compute_player_score_per_race_updates_players_across_different_championships(
        self,
    ):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        self._create_race_result(
            race=self.race, driver=self.driver_2, position=2, points=18
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        PlayerRaceChoice.objects.create(
            player=self.player_b, race=self.race, driver=self.driver_2, spent_amount=90
        )

        stats = player_scoring.compute_player_score_per_race(race=self.race)

        self.assertEqual(stats["players_updated"], 2)
        self.player_a.refresh_from_db()
        self.player_b.refresh_from_db()
        self.assertEqual(self.player_a.total_score, 25)
        self.assertEqual(self.player_b.total_score, 18)

    def test_compute_player_score_per_race_aggregates_total_score_across_multiple_races(
        self,
    ):
        self._create_race_result(
            race=self.race, driver=self.driver_1, position=1, points=25
        )
        self._create_race_result(
            race=self.second_race, driver=self.driver_1, position=2, points=18
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a, race=self.race, driver=self.driver_1, spent_amount=100
        )
        PlayerRaceChoice.objects.create(
            player=self.player_a,
            race=self.second_race,
            driver=self.driver_1,
            spent_amount=100,
        )

        player_scoring.compute_player_score_per_race(race=self.race)
        player_scoring.compute_player_score_per_race(race=self.second_race)

        self.player_a.refresh_from_db()
        self.assertEqual(self.player_a.total_score, 43)
        self.assertEqual(
            PlayerRaceResult.objects.filter(player=self.player_a).count(), 2
        )


class PlayerQualifyingPointsTests(TestCase):
    """#166: qualifying points (∂) saved per player and qualifying."""

    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Suzuka", country="Japan", location="Suzuka", api_id="c-suz"
        )
        team = Team.objects.create(
            name="Delta Team", short_name="DLT", api_id="t-dlt", nationality="JP"
        )
        self.drivers = [
            Driver.objects.create(
                first_name=f"Dp{number}",
                last_name="Driver",
                number=60 + number,
                short_name=f"DP{number}",
                team=team,
                season=2026,
                api_id=f"dp-drv-{number}",
            )
            for number in (1, 2, 3)
        ]
        self.championship = Championship.objects.create(name="Delta Cup", year=2026)
        league = League.objects.create(championship=self.championship, name="L")
        self.chooser, self.missing = [
            ChampionshipPlayer.objects.create(
                user=get_user_model().objects.create_user(
                    username=name, email=f"{name}@example.com", password="pw"
                ),
                championship=self.championship,
                league=league,
                player_name=name,
            )
            for name in ("delta-chooser", "delta-missing")
        ]
        self.regular = self._qualifying(1, "regular")
        self.sprint_weekend = self._qualifying(2, "sprint")

    def _qualifying(self, round_number, weekend_type):
        weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name=f"Delta GP {round_number}",
            round_number=round_number,
            season=2026,
            weekend_type=weekend_type,
            qualifying_start=timezone.now() - timedelta(days=1),
        )
        qualifying = Qualifying.objects.create(weekend=weekend, type="regular")
        race = Race.objects.create(weekend=weekend, type="regular")
        # Grid reversed from the classification (e.g. grid penalties)
        for position, driver in enumerate(self.drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=qualifying, driver=driver, position=position
            )
            RaceStartingGrid.objects.create(
                race=race, driver=driver, position=len(self.drivers) + 1 - position
            )
        return qualifying

    def _saved(self, player, qualifying):
        return PlayerQualifyingResult.objects.get(
            player=player, qualifying=qualifying
        ).qualifying_points

    def test_regular_pick_saved_from_the_grid_missed_choice_has_no_row(self):
        # Pole in qualifying, third on the grid: the grid counts
        PlayerQualifyingChoice.objects.create(
            player=self.chooser, qualifying=self.regular, driver=self.drivers[0]
        )

        self.assertEqual(
            player_scoring.compute_player_qualifying_points(qualifying=self.regular), 1
        )
        player_scoring.compute_player_qualifying_points(qualifying=self.regular)

        self.assertEqual(
            self._saved(self.chooser, self.regular),
            bonuses.get_regular_qualifying_bonus_rule(3)["qualifying_points"],
        )
        self.assertEqual(PlayerQualifyingResult.objects.count(), 1)
        self.assertFalse(
            PlayerQualifyingResult.objects.filter(player=self.missing).exists()
        )

    def test_sprint_weekend_multichoice_level_saved(self):
        PlayerQualifyingMultiChoice.objects.create(
            player=self.chooser,
            qualifying=self.sprint_weekend,
            driver=self.drivers[0],
            selection_slot="q1_pass",
        )
        with patch.object(bonuses, "resolve_multichoice_level", return_value="q2_pass"):
            player_scoring.compute_player_qualifying_points(
                qualifying=self.sprint_weekend
            )

        self.assertEqual(
            self._saved(self.chooser, self.sprint_weekend),
            bonuses.get_qualifying_multichoice_bonus_rule("q2_pass")["qualifying_points"],
        )

    def test_standings_read_the_saved_points(self):
        for qualifying, points in ((self.regular, 300), (self.sprint_weekend, 500)):
            PlayerQualifyingResult.objects.create(
                player=self.chooser, qualifying=qualifying, qualifying_points=points
            )

        stats = dashboard._qualifying_points_by_player(self.championship)

        mine = stats[self.chooser.id]
        self.assertEqual((mine["points"], mine["played"], mine["best"]), (800, 2, 500))
        self.assertNotIn(self.missing.id, stats)

    def test_rollback_removes_the_saved_points(self):
        PlayerQualifyingResult.objects.create(
            player=self.chooser, qualifying=self.regular, qualifying_points=300
        )
        EventProcessingStatus.objects.create(
            qualifying=self.regular,
            status=Status.PROCESSED,
            eligible_after=timezone.now(),
        )

        call_command(
            "rollback_event",
            season=2026,
            round=1,
            type="regular",
            event="qualifying",
            stdout=StringIO(),
        )

        self.assertFalse(PlayerQualifyingResult.objects.exists())

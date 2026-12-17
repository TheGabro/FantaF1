from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    Driver,
    League,
    PlayerRaceChoice,
    Race,
    Team,
    Weekend,
)
from fantaApp.services import costs, credit_consolidation as su, rules
from fantaApp.views import dashboard


class CreditConsolidationTests(TestCase):
    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Silverstone",
            country="UK",
            location="Silverstone",
            api_id="circuit-silverstone",
        )
        self.team = Team.objects.create(
            name="Consolidation Team",
            short_name="CNS",
            api_id="team-consolidation",
            nationality="British",
        )
        self.weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Consolidation GP",
            round_number=8,
            season=2026,
            weekend_type="sprint",
            sprint_qualifying_start=timezone.now() - timedelta(days=2),
            sprint_start=timezone.now() + timedelta(days=1),
            qualifying_start=timezone.now() + timedelta(days=2),
            race_start=timezone.now() + timedelta(days=3),
        )
        self.sprint_race = Race.objects.create(weekend=self.weekend, type="sprint")
        self.other_race = Race.objects.create(weekend=self.weekend, type="regular")

        self.driver = Driver.objects.create(
            first_name="Driver",
            last_name="Consolidation",
            number=44,
            short_name="CON",
            team=self.team,
            season=2026,
            api_id="drv-consolidation",
        )

        self.user_a = get_user_model().objects.create_user(
            username="consolidation-a",
            email="consolidation-a@example.com",
            password="password123",
        )
        self.championship_a = Championship.objects.create(
            name="Consolidation Cup A", year=2026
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
            player_name="Player A",
            available_credit=100,
        )

        self.user_b = get_user_model().objects.create_user(
            username="consolidation-b",
            email="consolidation-b@example.com",
            password="password123",
        )
        self.championship_b = Championship.objects.create(
            name="Consolidation Cup B", year=2026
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
            player_name="Player B",
            available_credit=100,
        )

    def _create_choice(self, *, player, race, spent_amount):
        return PlayerRaceChoice.objects.create(
            player=player,
            race=race,
            driver=self.driver,
            spent_amount=spent_amount,
        )

    def test_returns_zero_and_does_not_touch_credit_before_race_start(self):
        choice = self._create_choice(
            player=self.player_a, race=self.sprint_race, spent_amount=30
        )

        updated_count = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(updated_count, 0)
        self.player_a.refresh_from_db()
        self.assertEqual(self.player_a.available_credit, 100)
        choice.refresh_from_db()
        self.assertFalse(choice.credit_applied)

    def test_consolidates_credit_once_race_has_started(self):
        self._create_choice(
            player=self.player_a, race=self.sprint_race, spent_amount=30
        )
        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])

        updated_count = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(updated_count, 1)
        self.player_a.refresh_from_db()
        self.assertEqual(self.player_a.available_credit, 70)
        self.assertTrue(
            PlayerRaceChoice.objects.get(
                player=self.player_a, race=self.sprint_race
            ).credit_applied
        )

    def test_consolidation_is_idempotent(self):
        self._create_choice(
            player=self.player_a, race=self.sprint_race, spent_amount=30
        )
        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])

        first_run = su.consolidate_race_credits(race=self.sprint_race)
        second_run = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(first_run, 1)
        self.assertEqual(second_run, 0)
        self.player_a.refresh_from_db()
        self.assertEqual(self.player_a.available_credit, 70)

    def test_consolidates_multiple_players_across_different_championships(self):
        self._create_choice(
            player=self.player_a, race=self.sprint_race, spent_amount=30
        )
        self._create_choice(
            player=self.player_b, race=self.sprint_race, spent_amount=45
        )
        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])

        updated_count = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(updated_count, 2)
        self.player_a.refresh_from_db()
        self.player_b.refresh_from_db()
        self.assertEqual(self.player_a.available_credit, 70)
        self.assertEqual(self.player_b.available_credit, 55)

    def test_consolidation_ignores_choices_from_other_races(self):
        self._create_choice(
            player=self.player_a, race=self.sprint_race, spent_amount=30
        )
        other_choice = self._create_choice(
            player=self.player_a, race=self.other_race, spent_amount=999
        )
        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])
        # self.other_race e' di tipo "regular": usa weekend.race_start, ancora nel futuro

        updated_count = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(updated_count, 1)
        other_choice.refresh_from_db()
        self.assertFalse(other_choice.credit_applied)

    def test_consolidation_returns_zero_when_no_pending_choices_exist(self):
        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])

        updated_count = su.consolidate_race_credits(race=self.sprint_race)

        self.assertEqual(updated_count, 0)


class CancelledGrandPrixCreditTests(TestCase):
    """#161: every cancelled Grand Prix takes CANCELLED_GP_CREDIT, a recovered one gives it back."""

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Sakhir", country="Bahrain", location="Sakhir", api_id="circuit-sakhir"
        )
        self.weekends = [
            Weekend.objects.create(
                circuit=circuit, event_name=f"GP {n}", round_number=n, season=2026
            )
            for n in (1, 2, 3)
        ]
        self.championship = Championship.objects.create(name="Coppa", year=2026)
        league = League.objects.create(championship=self.championship, name="Unica")
        self.players = [
            ChampionshipPlayer.objects.create(
                user=get_user_model().objects.create_user(
                    username=name, email=f"{name}@example.com", password="x"
                ),
                championship=self.championship,
                league=league,
                player_name=name,
                available_credit=credit,
            )
            for name, credit in (("rich", 2000), ("poor", 30))
        ]

    def _cancel(self, *weekends, cancelled=True):
        for weekend in weekends:
            weekend.deleted_at = timezone.now() if cancelled else None
            weekend.save(update_fields=["deleted_at"])

    def _credits(self):
        return [
            ChampionshipPlayer.objects.get(pk=player.pk).available_credit
            for player in self.players
        ]

    def test_no_cancelled_gp_changes_nothing(self):
        self.assertEqual(su.apply_cancelled_gp_credits(season=2026), [])
        self.assertEqual(self._credits(), [2000, 30])

    def test_cancelled_gp_take_the_credit_even_below_zero(self):
        # #341: the full amount, so a recovery gives back exactly what was taken
        gp = rules.CANCELLED_GP_CREDIT
        self._cancel(self.weekends[0])
        su.apply_cancelled_gp_credits(season=2026)
        self.assertEqual(self._credits(), [2000 - gp, 30 - gp])

        self._cancel(self.weekends[1])
        su.apply_cancelled_gp_credits(season=2026)
        self.assertEqual(self._credits(), [2000 - 2 * gp, 30 - 2 * gp])
        self.championship.refresh_from_db()
        self.assertEqual(self.championship.cancelled_gp_applied, 2)

    def test_running_again_changes_nothing(self):
        self._cancel(*self.weekends[:2])
        su.apply_cancelled_gp_credits(season=2026)

        gp = rules.CANCELLED_GP_CREDIT
        self.assertEqual(su.apply_cancelled_gp_credits(season=2026), [])
        self.assertEqual(self._credits(), [2000 - 2 * gp, 30 - 2 * gp])

    def test_recovered_gp_gives_the_credit_back(self):
        self._cancel(*self.weekends[:2])
        su.apply_cancelled_gp_credits(season=2026)

        self._cancel(self.weekends[0], cancelled=False)
        su.apply_cancelled_gp_credits(season=2026)
        gp = rules.CANCELLED_GP_CREDIT
        self.assertEqual(self._credits(), [2000 - gp, 30 - gp])

    def test_cancelled_and_recovered_gp_leave_the_last_outbrake(self):
        """#341: 30 -> 30 - GP -> 30, the last outbrake stays used."""
        poor = self.players[1]
        poor.last_outbrake_race = Race.objects.create(weekend=self.weekends[2])
        poor.save(update_fields=["last_outbrake_race"])

        self._cancel(self.weekends[0])
        su.apply_cancelled_gp_credits(season=2026)
        self.assertEqual(self._credits()[1], 30 - rules.CANCELLED_GP_CREDIT)

        self._cancel(self.weekends[0], cancelled=False)
        su.apply_cancelled_gp_credits(season=2026)
        poor.refresh_from_db()
        self.assertEqual(poor.available_credit, 30)
        self.assertIsNotNone(poor.last_outbrake_race_id)

    def test_other_seasons_are_untouched(self):
        self._cancel(self.weekends[0])
        su.apply_cancelled_gp_credits(season=2027)
        self.assertEqual(self._credits(), [2000, 30])

    def test_choices_of_a_cancelled_gp_reserve_nothing(self):
        team = Team.objects.create(
            name="Fast Team", short_name="FST", api_id="team-fast", nationality="Italian"
        )
        driver = Driver.objects.create(
            first_name="Driver", last_name="Test", short_name="DRV",
            team=team, season=2026, api_id="driver-test",
        )
        for weekend in self.weekends[:2]:
            PlayerRaceChoice.objects.create(
                player=self.players[0],
                race=Race.objects.create(weekend=weekend),
                driver=driver,
                spent_amount=40,
            )
        self._cancel(self.weekends[0])

        self.assertEqual(costs.get_player_reserved_credit(player=self.players[0]), 40)

    def test_standings_count_only_the_races_held(self):
        for weekend in self.weekends:
            Race.objects.create(weekend=weekend)
        self._cancel(self.weekends[0])

        _, total_races, remaining_races = dashboard._season_standings_rows(
            self.championship, self.players
        )
        self.assertEqual((total_races, remaining_races), (2, 2))

    def test_command_dry_run_rolls_back(self):
        self._cancel(self.weekends[0])
        out = StringIO()
        with self.assertRaises(transaction.TransactionManagementError):
            call_command("apply_cancelled_gp_credits", season=2026, dry_run=True, stdout=out)

        self.assertIn(
            f"rich (Coppa (2026)): 2000 -> {2000 - rules.CANCELLED_GP_CREDIT}",
            out.getvalue(),
        )
        self.assertEqual(self._credits(), [2000, 30])

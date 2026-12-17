import json
import re
from decimal import Decimal
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from types import SimpleNamespace
from unittest import expectedFailure
from unittest.mock import Mock, patch

from django import forms
from django.conf import settings as django_settings
from django.contrib.staticfiles import finders
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.base import Message
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django.views.generic import RedirectView

from . import urls as fanta_urls
from .templatetags import countries
from .views import dashboard, invites
from .views import weekend as weekend_views

# In test DEBUG è sempre False, quindi lo storage WhiteNoise pretende il manifest
# prodotto da collectstatic e qualsiasi template con {% static %} esplode. I test
# che renderizzano pagine usano lo storage semplice, senza hash nei nomi.
TEST_STORAGES = {
    **django_settings.STORAGES,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

from .models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    Driver,
    DriverStanding,
    EventProcessingStatus,
    League,
    PlayerQualifyingChoice,
    Qualifying,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingPenalty,
    PlayerQualifyingResult,
    PlayerSprintQualifyingChoice,
    PlayerRaceResult,
    QualifyingResult,
    Race,
    RaceResult,
    RaceStartingGrid,
    Status,
    Team,
    Weekend,
    WeekendParticipant,
    PlayerRaceChoice,
)
from .services import event_processing as ep
from .services import player_choices as pc
from .services import bonuses
from .services import costs
from .services import credit_consolidation as su
from .services import player_scoring
from .services import enrollment
from .services import rules
from .services import standings
from .services import join_requests


class SprintRaceChoiceTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="player1",
            email="player1@example.com",
            password="password123",
        )
        self.client.force_login(self.user)

        self.championship = Championship.objects.create(name="Sprint Cup", year=2026)
        self.league = League.objects.create(
            championship=self.championship, name="League 1"
        )
        ChampionshipManager.objects.create(
            user=self.user, championship=self.championship
        )
        self.player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=self.league,
            player_name="Player One",
            available_credit=15,
        )

        self.circuit = Circuit.objects.create(
            name="Imola",
            country="Italy",
            location="Imola",
            api_id="circuit-imola",
        )
        self.weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Emilia Romagna GP",
            round_number=7,
            season=2026,
            weekend_type="sprint",
            sprint_qualifying_start=timezone.now() - timedelta(days=1),
            sprint_start=timezone.now() + timedelta(days=1),
            qualifying_start=timezone.now() + timedelta(days=2),
            race_start=timezone.now() + timedelta(days=3),
        )
        self.sprint_qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="sprint"
        )
        self.sprint_race = Race.objects.create(weekend=self.weekend, type="sprint")

        self.team = Team.objects.create(
            name="Fast Team",
            short_name="FST",
            api_id="team-fast",
            nationality="Italian",
        )

        self.driver_1 = self._create_driver(api_id="drv-1", number=11, short_name="AAA")
        self.driver_2 = self._create_driver(api_id="drv-2", number=12, short_name="BBB")
        self.driver_3 = self._create_driver(api_id="drv-3", number=13, short_name="CCC")

        QualifyingResult.objects.create(
            qualifying=self.sprint_qualifying,
            driver=self.driver_1,
            position=1,
        )
        QualifyingResult.objects.create(
            qualifying=self.sprint_qualifying,
            driver=self.driver_2,
            position=2,
        )
        QualifyingResult.objects.create(
            qualifying=self.sprint_qualifying,
            driver=self.driver_3,
            position=20,
        )
        for driver, position in ((self.driver_1, 1), (self.driver_2, 2), (self.driver_3, 20)):
            RaceStartingGrid.objects.create(
                race=self.sprint_race, driver=driver, position=position
            )

    def _create_driver(self, *, api_id, number, short_name):
        return Driver.objects.create(
            first_name=f"Driver{number}",
            last_name="Test",
            number=number,
            short_name=short_name,
            team=self.team,
            season=2026,
            api_id=api_id,
        )

    def test_sprint_qualifying_bands_2026(self):
        """#257: SQ1 hit from P17, SQ2 on P11-P16, SQ3 on P6-P10 (22 cars)."""
        slots = {"sq1": self.driver_1, "sq2": self.driver_2, "sq3": self.driver_3}
        for slot, driver in slots.items():
            PlayerSprintQualifyingChoice.objects.create(
                player=self.player,
                qualifying=self.sprint_qualifying,
                driver=driver,
                selection_slot=slot,
            )

        cases = {
            "sq1": {16: False, 17: True, 22: True},
            "sq2": {10: False, 11: True, 16: True, 17: False},
            "sq3": {5: False, 6: True, 10: True, 11: False},
        }
        for slot, expected_by_position in cases.items():
            for position, expected in expected_by_position.items():
                with self.subTest(slot=slot, position=position):
                    RaceStartingGrid.objects.filter(
                        race=self.sprint_race, driver=slots[slot]
                    ).update(position=position)
                    bonus = bonuses.get_sprint_qualifying_bonus(
                        player=self.player, qualifying=self.sprint_qualifying
                    )
                    self.assertEqual(bonus[f"{slot}_hit"], expected)

    def test_sprint_race_choice_blocks_when_credit_is_not_enough(self):
        url = reverse(
            "sprint_race_choice",
            args=[self.championship.id, self.weekend.id, self.sprint_race.id],
        )

        response = self.client.post(url, {"drivers": [self.driver_1.id]})

        self.assertRedirects(response, url)
        self.assertFalse(
            PlayerRaceChoice.objects.filter(
                player=self.player, race=self.sprint_race
            ).exists()
        )

    def test_sprint_race_choice_can_be_changed_before_event_start_without_scaling_credit(
        self,
    ):
        self.player.available_credit = 100
        self.player.save(update_fields=["available_credit"])

        pc.choose_sprint_race_drivers(
            player=self.player,
            race=self.sprint_race,
            drivers=[self.driver_3],
        )

        self.player.refresh_from_db()
        self.assertEqual(self.player.available_credit, 100)

        reserved_before_change = costs.get_player_reserved_credit(player=self.player)
        self.assertEqual(
            reserved_before_change,
            costs.get_sprint_race_driver_cost(20),
        )

        pc.choose_sprint_race_drivers(
            player=self.player,
            race=self.sprint_race,
            drivers=[self.driver_1],
        )

        selected_driver_ids = set(
            PlayerRaceChoice.objects.filter(
                player=self.player, race=self.sprint_race
            ).values_list("driver_id", flat=True)
        )
        self.assertSetEqual(selected_driver_ids, {self.driver_1.id})
        self.assertEqual(self.player.available_credit, 100)
        self.assertEqual(
            costs.get_player_reserved_credit(player=self.player),
            costs.get_sprint_race_driver_cost(1),
        )

    def test_started_sprint_race_applies_credit_only_once(self):
        self.player.available_credit = 40
        self.player.save(update_fields=["available_credit"])
        pc.choose_sprint_race_drivers(
            player=self.player,
            race=self.sprint_race,
            drivers=[self.driver_3],
        )

        self.weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.weekend.save(update_fields=["sprint_start"])

        su.consolidate_race_credits(race=self.sprint_race)
        self.player.refresh_from_db()

        expected_credit = 40 - costs.get_sprint_race_driver_cost(20)
        self.assertEqual(self.player.available_credit, expected_credit)
        self.assertEqual(
            PlayerRaceChoice.objects.filter(
                player=self.player, race=self.sprint_race, credit_applied=True
            ).count(),
            1,
        )

        su.consolidate_race_credits(race=self.sprint_race)
        self.player.refresh_from_db()
        self.assertEqual(self.player.available_credit, expected_credit)


class LastOutbrakeTests(TestCase):
    """#341: once per season a choice may take the balance below zero, down to MIN_CREDIT."""

    setUp = SprintRaceChoiceTests.setUp
    _create_driver = SprintRaceChoiceTests._create_driver

    def _cost(self, driver, race=None):
        race = race or self.sprint_race
        return pc.get_sprint_race_spent_amount(
            player=self.player,
            race=race,
            driver_ids=[driver.id],
            options_by_driver_id={
                option["driver"].id: option
                for option in costs.get_sprint_race_driver_options(race=race)
            },
        )

    def _set_credit(self, credit, last_outbrake_race=None):
        self.player.available_credit = credit
        self.player.last_outbrake_race = last_outbrake_race
        self.player.save(update_fields=["available_credit", "last_outbrake_race"])

    def _choose(self, driver, race=None):
        pc.choose_sprint_race_drivers(
            player=self.player, race=race or self.sprint_race, drivers=[driver]
        )
        self.player.refresh_from_db()

    def _next_race(self):
        """The sprint race of the following weekend, same grid."""
        weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Next GP",
            round_number=8,
            season=2026,
            weekend_type="sprint",
            sprint_start=timezone.now() + timedelta(days=8),
        )
        race = Race.objects.create(weekend=weekend, type="sprint")
        for driver, position in ((self.driver_1, 1), (self.driver_3, 20)):
            RaceStartingGrid.objects.create(race=race, driver=driver, position=position)
        return race

    def test_choice_down_to_min_credit_is_the_last_outbrake(self):
        self._set_credit(self._cost(self.driver_1) + rules.MIN_CREDIT)

        self._choose(self.driver_1)

        self.assertEqual(self.player.last_outbrake_race, self.sprint_race)
        self.assertEqual(costs.get_player_balance(player=self.player), rules.MIN_CREDIT)

    def test_choice_below_min_credit_is_refused(self):
        self._set_credit(self._cost(self.driver_1) + rules.MIN_CREDIT - 1)

        with self.assertRaisesMessage(ValidationError, "Crediti insufficienti"):
            self._choose(self.driver_1)
        self.player.refresh_from_db()
        self.assertIsNone(self.player.last_outbrake_race_id)

    def test_refusal_explains_the_last_outbrake_margin(self):
        # Balance 0: the 30 that can be spent are the margin, not credits left
        self._set_credit(0)
        cost = self._cost(self.driver_1)

        with self.assertRaisesMessage(
            ValidationError,
            f"questa scelta costa {cost} fantamilioni. Ne hai 0 e con l'ultima staccata "
            f"puoi scendere al massimo a −{-rules.MIN_CREDIT}: puoi spenderne al massimo "
            f"{-rules.MIN_CREDIT}.",
        ):
            self._choose(self.driver_1)

    def test_any_negative_balance_uses_the_last_outbrake(self):
        # -5: the margin down to MIN_CREDIT is lost, no choice on the next race
        self._set_credit(self._cost(self.driver_1) - 5)
        self._choose(self.driver_1)
        self.assertEqual(self.player.last_outbrake_race, self.sprint_race)

        next_race = self._next_race()
        self.assertFalse(costs.can_player_choose(player=self.player, race=next_race))
        with self.assertRaisesMessage(ValidationError, "ultima staccata"):
            self._choose(self.driver_3, race=next_race)

    def test_choice_down_to_zero_is_not_the_last_outbrake(self):
        self._set_credit(self._cost(self.driver_1))

        self._choose(self.driver_1)

        self.assertIsNone(self.player.last_outbrake_race_id)

    def test_changing_the_choice_back_above_zero_gives_the_last_outbrake_back(self):
        self._set_credit(self._cost(self.driver_1) - 5)
        self._choose(self.driver_1)

        self._choose(self.driver_3)

        self.assertIsNone(self.player.last_outbrake_race_id)

    def test_last_outbrake_choice_can_still_be_changed(self):
        self._set_credit(self._cost(self.driver_1) - 5, last_outbrake_race=self.sprint_race)

        self._choose(self.driver_1)

        self.assertEqual(self.player.last_outbrake_race, self.sprint_race)

    def test_free_choice_at_zero_before_the_last_outbrake(self):
        self._set_credit(0)

        self._choose(self.driver_3)

        self.assertIsNone(self.player.last_outbrake_race_id)
        self.assertEqual(
            costs.get_player_spendable_credit(player=self.player, exclude_race=self.sprint_race),
            -rules.MIN_CREDIT,
        )

    def test_negative_for_penalties_can_still_use_the_last_outbrake(self):
        self._set_credit(-10)
        self.assertEqual(
            costs.get_player_spendable_credit(player=self.player, exclude_race=self.sprint_race),
            -rules.MIN_CREDIT - 10,
        )
        self._choose(self.driver_3)
        self.assertEqual(self.player.last_outbrake_race, self.sprint_race)

        self._set_credit(rules.MIN_CREDIT - 1)
        self.assertFalse(costs.can_player_choose(player=self.player, race=self.sprint_race))

    def test_after_the_last_outbrake_choices_only_down_to_zero(self):
        # -30, Grand Prix recovered +85: plays again down to zero, then stops
        used_on = self._next_race()
        self._set_credit(self._cost(self.driver_1) - 1, last_outbrake_race=used_on)
        with self.assertRaisesMessage(ValidationError, "Crediti insufficienti"):
            self._choose(self.driver_1)

        self._set_credit(self._cost(self.driver_1), last_outbrake_race=used_on)
        self._choose(self.driver_1)
        self.assertEqual(self.player.last_outbrake_race, used_on)
        self.assertEqual(costs.get_player_balance(player=self.player), 0)

    def test_after_the_last_outbrake_no_free_choice_at_zero(self):
        self._set_credit(0, last_outbrake_race=self._next_race())

        with self.assertRaisesMessage(ValidationError, "ultima staccata"):
            self._choose(self.driver_3)


class GrandPrixChoiceTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="player2",
            email="player2@example.com",
            password="password123",
        )
        self.client.force_login(self.user)

        self.championship = Championship.objects.create(
            name="Grand Prix Cup", year=2026
        )
        self.league = League.objects.create(
            championship=self.championship, name="League GP"
        )
        ChampionshipManager.objects.create(
            user=self.user, championship=self.championship
        )
        self.player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=self.league,
            player_name="Player GP",
            available_credit=1300,
        )

        self.circuit = Circuit.objects.create(
            name="Monza",
            country="Italy",
            location="Monza",
            api_id="circuit-monza",
        )

        self.team = Team.objects.create(
            name="Grand Team",
            short_name="GRT",
            api_id="team-grand",
            nationality="Italian",
        )

        self.driver_1 = self._create_driver(
            api_id="gp-drv-1", number=21, short_name="DDD"
        )
        self.driver_2 = self._create_driver(
            api_id="gp-drv-2", number=22, short_name="EEE"
        )
        self.driver_3 = self._create_driver(
            api_id="gp-drv-3", number=23, short_name="FFF"
        )

        self.weekend_bundles = [
            self._create_regular_weekend_bundle(round_number)
            for round_number in range(1, 6)
        ]

    def _create_driver(self, *, api_id, number, short_name):
        return Driver.objects.create(
            first_name=f"Driver{number}",
            last_name="Test",
            number=number,
            short_name=short_name,
            team=self.team,
            season=2026,
            api_id=api_id,
        )

    def _create_regular_weekend_bundle(self, round_number):
        weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name=f"Weekend {round_number}",
            round_number=round_number,
            season=2026,
            weekend_type="regular",
            qualifying_start=timezone.now() - timedelta(days=2),
            race_start=timezone.now() + timedelta(days=round_number),
        )
        qualifying = Qualifying.objects.create(weekend=weekend, type="regular")
        race = Race.objects.create(weekend=weekend, type="regular")

        QualifyingResult.objects.create(
            qualifying=qualifying, driver=self.driver_1, position=1
        )
        QualifyingResult.objects.create(
            qualifying=qualifying, driver=self.driver_2, position=2
        )
        QualifyingResult.objects.create(
            qualifying=qualifying, driver=self.driver_3, position=10
        )
        for driver, position in ((self.driver_1, 1), (self.driver_2, 2), (self.driver_3, 10)):
            RaceStartingGrid.objects.create(race=race, driver=driver, position=position)

        return {"weekend": weekend, "qualifying": qualifying, "race": race}

    def test_race_driver_options_follow_starting_grid_not_qualifying(self):
        race = self.weekend_bundles[0]["race"]
        # Grid penalty: P10 in qualifying, P13 on the grid
        RaceStartingGrid.objects.filter(race=race, driver=self.driver_3).update(
            position=13
        )
        # Driver without a qualifying result still starts the race
        no_quali_driver = self._create_driver(
            api_id="drv-4", number=14, short_name="DDD"
        )
        RaceStartingGrid.objects.create(race=race, driver=no_quali_driver, position=20)

        options = {
            option["driver"].id: option
            for option in costs.get_race_driver_options(race=race)
        }

        self.assertEqual(options[self.driver_3.id]["grid_position"], 13)
        self.assertEqual(
            options[self.driver_3.id]["cost"],
            costs.get_regular_race_cost(
                grid_position=13, driver=self.driver_3, weekend=race.weekend
            ),
        )
        self.assertEqual(options[no_quali_driver.id]["grid_position"], 20)

    def _consolidated_choice_on_grid_penalty(self):
        """Pick drivers 1-2 at P1-P2, consolidate, then move driver 1 to P13."""
        race = self.weekend_bundles[0]["race"]
        pc.choose_regular_race_drivers(
            player=self.player,
            race=race,
            drivers=[self.driver_1, self.driver_2],
            pupillo_driver=self.driver_1,
        )
        spent = sum(
            PlayerRaceChoice.objects.filter(race=race).values_list(
                "spent_amount", flat=True
            )
        )
        PlayerRaceChoice.objects.filter(race=race).update(credit_applied=True)
        self.player.available_credit = 2000 - spent
        self.player.save(update_fields=["available_credit"])
        RaceStartingGrid.objects.filter(race=race, driver=self.driver_1).update(
            position=13
        )
        return race

    def test_recompute_race_costs_uses_grid_and_rebuilds_credit(self):
        race = self._consolidated_choice_on_grid_penalty()
        old_spent = PlayerRaceChoice.objects.get(
            race=race, driver=self.driver_1
        ).spent_amount

        call_command("recompute_race_costs", season=2026, stdout=StringIO())

        choice = PlayerRaceChoice.objects.get(race=race, driver=self.driver_1)
        self.assertLess(choice.spent_amount, old_spent)
        applied = sum(
            PlayerRaceChoice.objects.filter(player=self.player).values_list(
                "spent_amount", flat=True
            )
        )
        self.player.refresh_from_db()
        self.assertEqual(self.player.available_credit, 2000 - applied)

    def test_recompute_race_costs_aborts_on_hand_edited_credit(self):
        race = self._consolidated_choice_on_grid_penalty()
        self.player.available_credit += 50
        self.player.save(update_fields=["available_credit"])
        old_spent = PlayerRaceChoice.objects.get(
            race=race, driver=self.driver_1
        ).spent_amount

        with self.assertRaises(CommandError):
            call_command("recompute_race_costs", season=2026, stdout=StringIO())

        self.assertEqual(
            PlayerRaceChoice.objects.get(race=race, driver=self.driver_1).spent_amount,
            old_spent,
        )

    def test_regular_race_choice_requires_pupillo_among_selected_drivers(self):
        race = self.weekend_bundles[0]["race"]

        with self.assertRaisesMessage(
            ValidationError, "Il pupillo deve essere uno dei 2 piloti selezionati."
        ):
            pc.choose_regular_race_drivers(
                player=self.player,
                race=race,
                drivers=[self.driver_1, self.driver_2],
                pupillo_driver=self.driver_3,
            )

    def test_pupillo_discount_excess_lowers_the_other_driver(self):
        """#165, D.2: leftover pupillo discount goes to the other driver, the
        total never goes below 0, the qualifying malus is added afterwards."""

        def amounts(pupillo, other, credit_change=0):
            with patch.object(
                bonuses, "get_race_bonus", return_value={"credit_change": credit_change}
            ):
                result, _ = pc.get_regular_race_spent_amounts(
                    player=None,
                    race=None,
                    driver_ids=[1, 2],
                    pupillo_driver_id=1,
                    options_by_driver_id={
                        1: {**pupillo, "pupillo_cost": max(pupillo["cost"] - pupillo["pupillo_discount"], 0)},
                        2: {"cost": other},
                    },
                )
            return result

        # Pupillo 10 FM with a 20 FM discount, other driver 50 FM: 0 + 40
        self.assertEqual(amounts({"cost": 10, "pupillo_discount": 20}, 50), {1: 0, 2: 40})
        # Excess bigger than the other driver's cost: total stays at 0
        self.assertEqual(amounts({"cost": 0, "pupillo_discount": 20}, 5), {1: 0, 2: 0})
        # No excess: the other driver pays full price
        self.assertEqual(amounts({"cost": 30, "pupillo_discount": 20}, 50), {1: 10, 2: 50})
        # Qualifying malus is not offset by the pupillo discount
        self.assertEqual(
            sum(amounts({"cost": 0, "pupillo_discount": 20}, 5, credit_change=10).values()),
            10,
        )

    def test_regular_race_pupillo_discount_grows_on_consecutive_weekends_and_caps(self):
        for bundle in self.weekend_bundles[:4]:
            pc.choose_regular_race_drivers(
                player=self.player,
                race=bundle["race"],
                drivers=[self.driver_1, self.driver_2],
                pupillo_driver=self.driver_1,
            )

        fifth_race = self.weekend_bundles[4]["race"]
        result = pc.choose_regular_race_drivers(
            player=self.player,
            race=fifth_race,
            drivers=[self.driver_1, self.driver_2],
            pupillo_driver=self.driver_1,
        )

        self.assertEqual(
            costs.get_regular_race_pupillo_discount(
                player=self.player, race=fifth_race, driver=self.driver_1
            ),
            20,
        )
        self.assertEqual(result["pupillo_discount"], 20)
        self.assertEqual(
            result["total_spent_amount"],
            costs.get_regular_race_driver_cost_breakdown(
                grid_position=1,
                driver=self.driver_1,
                weekend=fifth_race.weekend,
            )["total_cost"]
            - 20
            + costs.get_regular_race_driver_cost_breakdown(
                grid_position=2,
                driver=self.driver_2,
                weekend=fifth_race.weekend,
            )["total_cost"],
        )

        pupillo_choice = PlayerRaceChoice.objects.get(
            player=self.player, race=fifth_race, driver=self.driver_1
        )
        non_pupillo_choice = PlayerRaceChoice.objects.get(
            player=self.player, race=fifth_race, driver=self.driver_2
        )
        self.assertTrue(pupillo_choice.is_pupillo)
        self.assertEqual(
            pupillo_choice.spent_amount,
            costs.get_regular_race_driver_cost_breakdown(
                grid_position=1,
                driver=self.driver_1,
                weekend=fifth_race.weekend,
            )["total_cost"]
            - 20,
        )
        self.assertFalse(non_pupillo_choice.is_pupillo)
        self.assertEqual(
            non_pupillo_choice.spent_amount,
            costs.get_regular_race_driver_cost_breakdown(
                grid_position=2,
                driver=self.driver_2,
                weekend=fifth_race.weekend,
            )["total_cost"],
        )

    def test_started_regular_race_applies_credit_only_once(self):
        first_race = self.weekend_bundles[0]["race"]
        result = pc.choose_regular_race_drivers(
            player=self.player,
            race=first_race,
            drivers=[self.driver_1, self.driver_2],
            pupillo_driver=self.driver_1,
        )

        first_race.weekend.race_start = timezone.now() - timedelta(minutes=5)
        first_race.weekend.save(update_fields=["race_start"])

        su.consolidate_race_credits(race=first_race)
        self.player.refresh_from_db()

        expected_credit = 1300 - result["total_spent_amount"]
        self.assertEqual(self.player.available_credit, expected_credit)
        self.assertEqual(
            PlayerRaceChoice.objects.filter(
                player=self.player, race=first_race, credit_applied=True
            ).count(),
            2,
        )

        su.consolidate_race_credits(race=first_race)
        self.player.refresh_from_db()
        self.assertEqual(self.player.available_credit, expected_credit)


class SprintWeekendRegularQualifyingBonusTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="player-bonus",
            email="bonus@example.com",
            password="password123",
        )

        self.championship = Championship.objects.create(name="Bonus Cup", year=2026)
        self.league = League.objects.create(
            championship=self.championship, name="Bonus League"
        )
        ChampionshipManager.objects.create(
            user=self.user, championship=self.championship
        )
        self.player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=self.league,
            player_name="Bonus Player",
            available_credit=500,
        )

        self.circuit = Circuit.objects.create(
            name="Spa",
            country="Belgium",
            location="Spa",
            api_id="circuit-spa",
        )
        self.team = Team.objects.create(
            name="Bonus Team",
            short_name="BON",
            api_id="team-bonus",
            nationality="Belgian",
        )

        self.drivers = [
            Driver.objects.create(
                first_name=f"Driver{index}",
                last_name="Bonus",
                number=30 + index,
                short_name=f"B{index:02d}"[-3:],
                team=self.team,
                season=2026,
                api_id=f"bonus-drv-{index}",
            )
            for index in range(1, 16)
        ]

        self.weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name="Sprint Weekend Bonus",
            round_number=4,
            season=2026,
            weekend_type="sprint",
            sprint_qualifying_start=timezone.now() - timedelta(days=3),
            qualifying_start=timezone.now() - timedelta(days=2),
            race_start=timezone.now() + timedelta(days=1),
        )
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        self.race = Race.objects.create(weekend=self.weekend, type="regular")

        for index, driver in enumerate(self.drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=self.qualifying,
                driver=driver,
                q1_time=timedelta(minutes=1, seconds=index),
                q2_time=timedelta(minutes=1, seconds=10 + index)
                if index <= 15
                else None,
                q3_time=timedelta(minutes=1, seconds=20 + index)
                if index <= 8
                else None,
                position=index,
            )
            RaceStartingGrid.objects.create(
                race=self.race, driver=driver, position=index
            )

        for driver in self.drivers[9:15]:
            PlayerQualifyingMultiChoice.objects.create(
                player=self.player,
                qualifying=self.qualifying,
                selection_slot="q1_pass",
                driver=driver,
            )

        for driver in self.drivers[3:8]:
            PlayerQualifyingMultiChoice.objects.create(
                player=self.player,
                qualifying=self.qualifying,
                selection_slot="q2_pass",
                driver=driver,
            )

    def test_multichoice_level_on_grid_uses_position_thresholds(self):
        grid = {
            driver_id: SimpleNamespace(driver_id=driver_id, position=position)
            for driver_id, position in enumerate(range(1, 23), start=1)
        }
        choices_by_slot = {
            "q1_pass": [11, 12, 13, 14, 15, 16],  # grid P11-P16: pass Q1
            "q2_pass": [4, 5, 6, 7, 8],  # grid P4-P8: pass Q2
            "q3_top3": [1, 2, 3],
        }
        self.assertEqual(
            bonuses.resolve_multichoice_level(
                choices_by_slot=choices_by_slot, results_by_driver_id=grid, on_grid=True
            ),
            "q3_top3",
        )

        # One Q1 pick starts P17 (e.g. grid penalty): no level reached
        choices_by_slot["q1_pass"][-1] = 17
        self.assertEqual(
            bonuses.resolve_multichoice_level(
                choices_by_slot=choices_by_slot, results_by_driver_id=grid, on_grid=True
            ),
            "none",
        )

    def test_regular_race_bonus_reaches_q2_tier_when_top3_is_not_matched(self):
        for driver in (self.drivers[0], self.drivers[1], self.drivers[8]):
            PlayerQualifyingMultiChoice.objects.create(
                player=self.player,
                qualifying=self.qualifying,
                selection_slot="q3_top3",
                driver=driver,
            )

        bonus = bonuses.get_race_bonus(player=self.player, race=self.race)

        self.assertEqual(bonus["level"], "q2_pass")
        self.assertEqual(bonus["credit_change"], -30)  # negativo = sconto
        self.assertEqual(bonus["points_multiplier"], Decimal("1.2"))

    def test_regular_race_bonus_discount_is_applied_to_total_spent_amount(self):
        for driver in self.drivers[:3]:
            PlayerQualifyingMultiChoice.objects.create(
                player=self.player,
                qualifying=self.qualifying,
                selection_slot="q3_top3",
                driver=driver,
            )

        result = pc.choose_regular_race_drivers(
            player=self.player,
            race=self.race,
            drivers=[self.drivers[0], self.drivers[1]],
            pupillo_driver=self.drivers[0],
        )

        self.assertEqual(result["qualifying_bonus_level"], "q3_top3")
        self.assertEqual(
            result["qualifying_bonus_credit_change"], -50
        )  # negativo = sconto
        self.assertEqual(result["qualifying_bonus_points_multiplier"], Decimal("2"))
        self.assertEqual(result["total_spent_amount"], 200)
        self.assertEqual(
            sum(
                PlayerRaceChoice.objects.filter(
                    player=self.player, race=self.race
                ).values_list("spent_amount", flat=True)
            ),
            200,
        )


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


class SyncCancelledWeekendsTests(TestCase):
    """#161: OpenF1 is_cancelled marks the weekend whose race falls inside the meeting."""

    COMMAND = "fantaApp.management.commands.sync_cancelled_weekends"
    UTC = dt_timezone.utc

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Sakhir", country="Bahrain", location="Sakhir", api_id="circuit-sakhir"
        )
        self.april = Weekend.objects.create(
            circuit=circuit, event_name="Bahrain Grand Prix", round_number=4, season=2026,
            race_start=datetime(2026, 4, 12, 15, tzinfo=self.UTC),
        )
        self.october = Weekend.objects.create(
            circuit=circuit, event_name="Bahrain Grand Prix", round_number=16, season=2026,
            race_start=datetime(2026, 10, 4, 12, tzinfo=self.UTC),
        )
        championship = Championship.objects.create(name="Coppa", year=2026)
        self.player = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="rich", email="rich@example.com", password="x"
            ),
            championship=championship,
            league=League.objects.create(championship=championship, name="Unica"),
            player_name="rich",
        )

    def _meeting(self, day_from, day_to, is_cancelled, name="Bahrain Grand Prix"):
        return {
            "name": name,
            "start": datetime(*day_from, tzinfo=self.UTC),
            "end": datetime(*day_to, 18, tzinfo=self.UTC),
            "is_cancelled": is_cancelled,
        }

    def _sync(self, meetings, **options):
        out = StringIO()
        with patch(f"{self.COMMAND}.get_meetings", return_value=meetings):
            call_command("sync_cancelled_weekends", season=2026, stdout=out, **options)
        return out.getvalue()

    def _state(self):
        self.april.refresh_from_db()
        self.october.refresh_from_db()
        self.player.refresh_from_db()
        return (
            self.april.deleted_at is not None,
            self.october.deleted_at is not None,
            self.player.available_credit,
        )

    def test_cancelled_meeting_marks_the_weekend_of_its_dates(self):
        self._sync([
            self._meeting((2026, 4, 10), (2026, 4, 12), True),
            self._meeting((2026, 10, 2), (2026, 10, 4), False),
        ])

        self.assertEqual(
            self._state(), (True, False, 2000 - rules.CANCELLED_GP_CREDIT)
        )

    def test_flag_gone_recovers_the_weekend(self):
        self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), True)])
        self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), False)])

        self.assertEqual(self._state(), (False, False, 2000))

    def test_race_moved_by_some_hours_still_matches(self):
        # Miami 2026: planned at 20:00 UTC, OpenF1 meeting ends at 19:00
        self.april.race_start = datetime(2026, 4, 12, 20, tzinfo=self.UTC)
        self.april.save(update_fields=["race_start"])
        meeting = self._meeting((2026, 4, 10), (2026, 4, 12), True)
        meeting["end"] = datetime(2026, 4, 12, 19, tzinfo=self.UTC)

        self._sync([meeting])

        self.assertEqual(
            self._state(), (True, False, 2000 - rules.CANCELLED_GP_CREDIT)
        )

    def test_meeting_without_weekend_is_only_reported(self):
        out = self._sync([self._meeting((2026, 5, 1), (2026, 5, 3), False, name="Miami Grand Prix")])

        self.assertIn("Miami Grand Prix (01/05) has no weekend in the calendar", out)
        self.assertEqual(self._state(), (False, False, 2000))

    def test_dry_run_rolls_back_weekends_and_credits(self):
        with self.assertRaises(transaction.TransactionManagementError):
            self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), True)], dry_run=True)

        self.assertEqual(self._state(), (False, False, 2000))

    def test_openf1_locked_fails_the_command(self):
        from .services.sources.base import ResultsNotAvailable

        with patch(f"{self.COMMAND}.get_meetings", side_effect=ResultsNotAvailable("locked")):
            with self.assertRaises(CommandError):
                call_command("sync_cancelled_weekends", season=2026, stdout=StringIO())

    def test_get_meetings_skips_the_tests(self):
        from .services.sources import openF1Source

        rows = [
            {"meeting_name": "Pre-Season Testing", "date_start": "2026-02-11T07:00:00+00:00",
             "date_end": "2026-02-13T16:00:00+00:00", "is_cancelled": False},
            {"meeting_name": "Bahrain Grand Prix", "date_start": "2026-04-10T11:30:00+00:00",
             "date_end": "2026-04-12T17:00:00+00:00", "is_cancelled": True},
        ]
        response = Mock(status_code=200, json=Mock(return_value=rows))
        with patch(f"{openF1Source.__name__}._get", return_value=response):
            meetings = openF1Source.get_meetings(2026)

        self.assertEqual(
            meetings,
            [{
                "name": "Bahrain Grand Prix",
                "start": datetime(2026, 4, 10, 11, 30, tzinfo=self.UTC),
                "end": datetime(2026, 4, 12, 17, tzinfo=self.UTC),
                "is_cancelled": True,
            }],
        )


class MissedGrandPrixChoicePenaltyTests(TestCase):
    """Penalties for a missed Grand Prix choice (C.3, #154)."""

    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Monaco", country="Monaco", location="Monte Carlo", api_id="c-mon"
        )
        self.team = Team.objects.create(
            name="Penalty Team", short_name="PEN", api_id="t-pen", nationality="IT"
        )
        self.driver_1 = self._create_driver(1)
        self.driver_2 = self._create_driver(2)
        self.races = [self._create_race(round_number) for round_number in (1, 2, 3, 4)]

        self.championship = Championship.objects.create(name="Penalty Cup", year=2026)
        league = League.objects.create(championship=self.championship, name="L")
        self.chooser_low, self.chooser_high, self.missing = [
            ChampionshipPlayer.objects.create(
                user=get_user_model().objects.create_user(
                    username=name, email=f"{name}@example.com", password="pw"
                ),
                championship=self.championship,
                league=league,
                player_name=name,
                available_credit=1000,
            )
            for name in ("low", "high", "missing")
        ]

    def _create_driver(self, number):
        return Driver.objects.create(
            first_name=f"Pen{number}",
            last_name="Driver",
            number=90 + number,
            short_name=f"PN{number}",
            team=self.team,
            season=2026,
            api_id=f"pen-drv-{number}",
        )

    def _create_race(self, round_number):
        weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name=f"Penalty GP {round_number}",
            round_number=round_number,
            season=2026,
            qualifying_start=timezone.now() - timedelta(days=2),
            race_start=timezone.now() - timedelta(days=1),
        )
        Qualifying.objects.create(weekend=weekend, type="regular")
        return Race.objects.create(weekend=weekend, type="regular")

    def _choose(self, player, race, spent_amount):
        PlayerRaceChoice.objects.create(
            player=player, race=race, driver=self.driver_1, spent_amount=spent_amount
        )

    def _result(self, player, race):
        return PlayerRaceResult.objects.get(player=player, race=race)

    def test_charges_lowest_spend_among_players_who_chose(self):
        self._choose(self.chooser_low, self.races[0], 30)
        self._choose(self.chooser_high, self.races[0], 120)

        player_scoring.compute_player_score_per_race(race=self.races[0])

        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, 970)
        result = self._result(self.missing, self.races[0])
        self.assertTrue(result.missed_choice)
        self.assertEqual(result.credit_spent, 30)
        self.assertEqual(result.total_points, 0)

    def test_points_penalty_starts_from_third_missed_choice(self):
        for race in self.races:
            self._choose(self.chooser_low, race, 0)
            player_scoring.compute_player_score_per_race(race=race)

        self.assertEqual(
            [self._result(self.missing, race).total_points for race in self.races],
            [0, 0, -5, -10],
        )
        self.missing.refresh_from_db()
        self.assertEqual(self.missing.total_score, -15)

    def test_nobody_chose_no_credit_penalty_but_counter_goes_up(self):
        for race in self.races[:3]:
            player_scoring.compute_player_score_per_race(race=race)

        for player in (self.chooser_low, self.chooser_high, self.missing):
            player.refresh_from_db()
            self.assertEqual(player.available_credit, 1000)
            self.assertEqual(self._result(player, self.races[2]).total_points, -5)

    def test_qualifying_malus_is_charged_on_top_and_discount_is_lost(self):
        self._choose(self.chooser_low, self.races[0], 30)
        qualifying = self.races[0].weekend.qualifyings.get()
        # missing picked the last on the grid: +30 malus (rules.py, P22)
        RaceStartingGrid.objects.create(
            race=self.races[0], driver=self.driver_1, position=22
        )
        PlayerQualifyingChoice.objects.create(
            player=self.missing, qualifying=qualifying, driver=self.driver_1
        )
        # chooser_high picked P6: a -25 discount, lost without a GP choice
        RaceStartingGrid.objects.create(
            race=self.races[0], driver=self.driver_2, position=6
        )
        PlayerQualifyingChoice.objects.create(
            player=self.chooser_high, qualifying=qualifying, driver=self.driver_2
        )

        player_scoring.compute_player_score_per_race(race=self.races[0])

        self.assertEqual(self._result(self.missing, self.races[0]).credit_spent, 60)
        self.assertEqual(
            self._result(self.chooser_high, self.races[0]).credit_spent, 30
        )

    def test_missed_qualifying_malus_is_not_charged_again(self):
        # Missed both the qualifying (#153) and the Grand Prix: the qualifying
        # malus was already charged on its own after the qualifying
        self._choose(self.chooser_low, self.races[0], 30)
        PlayerQualifyingPenalty.objects.create(
            player=self.missing,
            qualifying=self.races[0].weekend.qualifyings.get(),
            credit_charged=30,
        )

        player_scoring.compute_player_score_per_race(race=self.races[0])

        self.assertEqual(self._result(self.missing, self.races[0]).credit_spent, 30)

    def test_out_of_credits_no_points_penalty(self):
        self.missing.available_credit = 0
        self.missing.save(update_fields=["available_credit"])
        for race in self.races:
            self._choose(self.chooser_low, race, 0)
            player_scoring.compute_player_score_per_race(race=race)

        self.assertEqual(
            [self._result(self.missing, race).total_points for race in self.races],
            [0, 0, 0, 0],
        )

    def test_credits_go_below_zero_without_last_outbrake(self):
        # #341: the penalty is charged in full and never triggers the last outbrake
        self._choose(self.chooser_low, self.races[0], 30)
        self.missing.available_credit = 10
        self.missing.save()

        player_scoring.compute_player_score_per_race(race=self.races[0])

        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, -20)
        self.assertEqual(self._result(self.missing, self.races[0]).credit_spent, 30)
        self.assertIsNone(self.missing.last_outbrake_race_id)

    def test_running_again_charges_credits_once(self):
        self._choose(self.chooser_low, self.races[0], 30)

        player_scoring.compute_player_score_per_race(race=self.races[0])
        player_scoring.compute_player_score_per_race(race=self.races[0])

        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, 970)

    def test_sprint_race_has_no_penalty(self):
        sprint = Race.objects.create(weekend=self.races[0].weekend, type="sprint")

        player_scoring.compute_player_score_per_race(race=sprint)

        self.assertFalse(PlayerRaceResult.objects.filter(race=sprint).exists())

    @override_settings(STORAGES=TEST_STORAGES)
    def test_player_sees_penalty_in_my_choices_and_race_results(self):
        self._choose(self.chooser_low, self.races[0], 30)
        player_scoring.compute_player_score_per_race(race=self.races[0])
        self.client.force_login(self.missing.user)
        race = self.races[0]

        for url in (
            reverse("championship_my_choices", args=[self.championship.pk]),
            reverse(
                "regular_race_results",
                args=[self.championship.pk, race.weekend.pk, race.pk],
            ),
        ):
            response = self.client.get(url)
            self.assertContains(response, "Penalità")
            self.assertContains(response, "addebitati")
            self.assertContains(response, "30 FM")


@override_settings(STORAGES=TEST_STORAGES)
class LoginNextRedirectTests(TestCase):
    """F0: il ritorno dal login, su cui poggia ogni link d'invito."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user(
            username="next-user",
            email="next@example.com",
            password="password123",
        )

    def test_login_returns_to_requested_internal_page(self):
        target = reverse("user_dashboard")
        response = self.client.post(
            reverse("login"),
            {"identifier": "next-user", "password": "password123", "next": target},
        )

        self.assertRedirects(response, target)

    def test_login_ignores_external_next(self):
        response = self.client.post(
            reverse("login"),
            {
                "identifier": "next-user",
                "password": "password123",
                "next": "https://evil.example.com/",
            },
        )

        self.assertRedirects(response, reverse("user_dashboard"))

    def test_register_logs_in_and_returns_to_next(self):
        # #94: dopo l'iscrizione si entra subito e si torna a next (es. un invito).
        target = reverse("create_championship")
        response = self.client.post(
            reverse("register"),
            {
                "username": "brand-new",
                "email": "brand-new@example.com",
                "password": "Pista-Monza-1922",
                "password2": "Pista-Monza-1922",
                "next": target,
            },
        )

        self.assertRedirects(response, target)
        self.assertEqual(
            int(self.client.session["_auth_user_id"]),
            get_user_model().objects.get(username="brand-new").pk,
        )


@override_settings(STORAGES=TEST_STORAGES)
class GameLandingTests(TestCase):
    """/game/ presenta il gioco a tutti; i pulsanti dipendono dal login (#90)."""

    def test_anonymous_visitor_sees_sign_up_and_login_cards(self):
        response = self.client.get(reverse("game"))

        self.assertContains(response, "Inizia a giocare")
        self.assertContains(response, "Bentornato in griglia")
        self.assertNotContains(response, "Bentornato, ")

    def test_logged_in_user_sees_link_to_championships_instead_of_cards(self):
        user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("game"))

        self.assertContains(response, "Bentornato, pilota")
        self.assertContains(response, f'href="{reverse("user_dashboard")}"')
        self.assertNotContains(response, "Inizia a giocare")
        self.assertNotContains(response, "Bentornato in griglia")


class RaceResultsLoginRequiredTests(TestCase):
    """#51: le pagine dei risultati gara chiedono il login come le altre del weekend."""

    def test_anonymous_users_are_sent_to_login(self):
        for url_name in ("sprint_race_results", "regular_race_results"):
            with self.subTest(url_name=url_name):
                # Il login scatta prima di ogni accesso al database: bastano id qualsiasi.
                url = reverse(url_name, args=[1, 1, 1])
                response = self.client.get(url)

                self.assertRedirects(
                    response,
                    f"{reverse('login')}?next={url}",
                    fetch_redirect_response=False,
                )


@override_settings(STORAGES=TEST_STORAGES)
class CreateChampionshipTests(TestCase):
    """F1: chi crea il campionato entra anche come giocatore."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="organizzatore",
            email="organizzatore@example.com",
            password="password123",
        )
        self.client.force_login(self.user)

    def _payload(self, **overrides):
        payload = {
            "name": "Coppa Amici",
            "leagues-TOTAL_FORMS": "2",
            "leagues-INITIAL_FORMS": "0",
            "leagues-MIN_NUM_FORMS": "0",
            "leagues-MAX_NUM_FORMS": "1000",
            "leagues-0-name": "Serie A",
            "leagues-1-name": "Serie B",
            "join_as_player": "on",
            "player_name": "Dave",
            "player_league_index": "1",
        }
        payload.update(overrides)
        return payload

    def test_form_page_offers_the_player_fields(self):
        response = self.client.get(reverse("create_championship"))

        self.assertContains(response, "Partecipo anch")
        self.assertContains(response, "id_player_league_index")
        self.assertContains(response, 'value="organizzatore"')

    def test_creator_becomes_player_in_the_chosen_league(self):
        self.client.post(reverse("create_championship"), self._payload())

        championship = Championship.objects.get(name="Coppa Amici")
        player = ChampionshipPlayer.objects.get(
            user=self.user, championship=championship
        )
        self.assertEqual(player.player_name, "Dave")
        self.assertEqual(player.league.name, "Serie B")
        self.assertEqual(player.available_credit, 2000)
        self.assertTrue(
            ChampionshipManager.objects.filter(
                user=self.user, championship=championship
            ).exists()
        )

    def test_new_player_credit_is_net_of_the_cancelled_gp(self):
        # #161: 2 GP already cancelled -> 2000 - 2 x CANCELLED_GP_CREDIT
        championship = Championship.objects.create(
            name="Coppa Ridotta", year=2026, cancelled_gp_applied=2
        )
        league = League.objects.create(championship=championship, name="Unica")
        player = ChampionshipPlayer.objects.create(
            user=self.user, championship=championship, league=league, player_name="Dave"
        )
        self.assertEqual(
            player.available_credit, 2000 - 2 * rules.CANCELLED_GP_CREDIT
        )

        # A credit given on creation is kept
        other = get_user_model().objects.create_user(
            username="other", email="other@example.com", password="x"
        )
        player = ChampionshipPlayer.objects.create(
            user=other,
            championship=championship,
            league=league,
            player_name="Eve",
            available_credit=100,
        )
        self.assertEqual(player.available_credit, 100)

    def test_player_name_defaults_to_username(self):
        self.client.post(reverse("create_championship"), self._payload(player_name=""))

        player = ChampionshipPlayer.objects.get(user=self.user)
        self.assertEqual(player.player_name, "organizzatore")

    def test_out_of_range_league_index_falls_back_to_the_first_league(self):
        self.client.post(
            reverse("create_championship"), self._payload(player_league_index="99")
        )

        player = ChampionshipPlayer.objects.get(user=self.user)
        self.assertEqual(player.league.name, "Serie A")

    def test_manager_can_stay_out_of_the_game(self):
        payload = self._payload()
        del payload["join_as_player"]
        self.client.post(reverse("create_championship"), payload)

        championship = Championship.objects.get(name="Coppa Amici")
        self.assertTrue(
            ChampionshipManager.objects.filter(
                user=self.user, championship=championship
            ).exists()
        )
        self.assertFalse(
            ChampionshipPlayer.objects.filter(
                user=self.user, championship=championship
            ).exists()
        )

    def test_failed_creation_leaves_nothing_behind(self):
        Championship.objects.create(name="Coppa Amici", year=timezone.now().year)

        self.client.post(reverse("create_championship"), self._payload())

        self.assertEqual(Championship.objects.filter(name="Coppa Amici").count(), 1)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.user).exists())

    # #394: the server picks the season, next year's once this one is over.

    def _weekend(self, round_number, race_in, **extra):
        """Weekend of this year's season whose Grand Prix starts `race_in` from now."""
        circuit, _ = Circuit.objects.get_or_create(
            api_id="yas_marina",
            defaults={"name": "Yas Marina", "country": "UAE", "location": "Abu Dhabi"},
        )
        return Weekend.objects.create(
            circuit=circuit,
            event_name=f"GP {round_number}",
            round_number=round_number,
            season=timezone.now().year,
            race_start=timezone.now() + race_in,
            **extra,
        )

    def _created_year(self, **overrides):
        self.client.post(reverse("create_championship"), self._payload(**overrides))
        return Championship.objects.get(name="Coppa Amici").year

    def test_current_season_while_the_calendar_is_not_loaded(self):
        self.assertEqual(self._created_year(), timezone.now().year)

    def test_current_season_until_the_last_gp_starts(self):
        self._weekend(1, timedelta(days=-7))
        self._weekend(2, timedelta(days=7))

        self.assertEqual(self._created_year(), timezone.now().year)

    def test_next_season_once_the_last_gp_has_started(self):
        self._weekend(1, timedelta(days=-7))
        next_year = timezone.now().year + 1

        response = self.client.get(reverse("create_championship"))
        self.assertContains(response, f"Stagione {next_year}")
        # A posted year is ignored
        self.assertEqual(self._created_year(year=next_year - 1), next_year)

    def test_cancelled_last_gp_does_not_keep_the_season_open(self):
        self._weekend(1, timedelta(days=-7))
        self._weekend(2, timedelta(days=7), deleted_at=timezone.now())

        self.assertEqual(self._created_year(), timezone.now().year + 1)

    # #157: il form si apre in un pop-up di I miei campionati.

    def test_dashboard_buttons_open_the_create_dialog(self):
        response = self.client.get(reverse("user_dashboard"))

        self.assertContains(response, 'id="create-championship-dialog"')
        self.assertContains(response, 'name="from_dialog"')
        # Senza JavaScript restano link alla pagina del form.
        self.assertContains(
            response,
            f'href="{reverse("create_championship")}" class="btn-primary"'
            " data-open-create-dialog",
        )
        self.assertFalse(response.context["open_create_dialog"])

    def test_dialog_creation_lands_on_the_new_championship(self):
        response = self.client.post(
            reverse("create_championship"), self._payload(from_dialog="1")
        )

        championship = Championship.objects.get(name="Coppa Amici")
        self.assertRedirects(
            response,
            reverse("championship_info", args=[championship.id]),
            fetch_redirect_response=False,
        )

    def test_dialog_errors_reopen_the_dialog_on_the_dashboard(self):
        Championship.objects.create(name="Coppa Amici", year=timezone.now().year)

        response = self.client.post(
            reverse("create_championship"), self._payload(from_dialog="1")
        )

        self.assertTemplateUsed(response, "fantaApp/user_dashboard.html")
        self.assertTrue(response.context["open_create_dialog"])
        self.assertContains(
            response, 'aria-labelledby="create-championship-title" open>'
        )
        # Un solo messaggio, il nostro: niente doppione del vincolo del modello.
        self.assertEqual(
            response.context["create_form"].non_field_errors(),
            ["Questo nome per il campionato è già in uso in questa stagione"],
        )

    def test_page_errors_stay_on_the_page(self):
        Championship.objects.create(name="Coppa Amici", year=timezone.now().year)

        response = self.client.post(reverse("create_championship"), self._payload())

        self.assertTemplateUsed(response, "fantaApp/create_championship.html")
        self.assertNotContains(response, 'name="from_dialog"')

    def test_create_page_has_no_inline_script(self):
        """#67: il JavaScript del form sta in un file statico."""
        response = self.client.get(reverse("create_championship"))

        self.assertContains(response, "fantaApp/js/create-championship.js")
        self.assertNotContains(response, "addEventListener")


@override_settings(STORAGES=TEST_STORAGES)
class DashboardStaffBadgeTests(TestCase):
    """#320: in I miei campionati chi gestisce il sito ha il badge «Staff»,
    non «Admin»; il pulsante «Pannello admin» resta."""

    BADGE = '<span class="badge-accent ml-2 align-middle not-italic">'

    ROLES = {
        "admin": {"is_staff": True, "is_superuser": True},
        "staff": {"is_staff": True},
        "user": {},
    }

    def _dashboard(self, role):
        user = get_user_model().objects.create_user(
            username=f"utente-{role}",
            email=f"{role}@example.com",
            password="pw123456!",
            **self.ROLES[role],
        )
        self.client.force_login(user)
        return self.client.get(reverse("user_dashboard"))

    def test_site_staff_has_the_staff_badge(self):
        for role in ("admin", "staff"):
            with self.subTest(role=role):
                response = self._dashboard(role)

                self.assertContains(response, f"{self.BADGE}Staff</span>")
                self.assertNotContains(response, f"{self.BADGE}Admin</span>")
                self.assertContains(response, "Pannello admin")

    def test_players_have_no_badge(self):
        response = self._dashboard("user")

        self.assertNotContains(response, self.BADGE)
        self.assertNotContains(response, "Pannello admin")


@override_settings(STORAGES=TEST_STORAGES)
class FormFieldErrorsLinkedTests(TestCase):
    """#292: a field with errors has aria-invalid and aria-describedby pointing
    to its error list (after the help text, if any), in every form of the site."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )

    def assertErrorsLinked(self, response, fields):
        html = response.content.decode()
        tags = {
            re.search(r'\bname="([^"]+)"', tag).group(1): tag
            for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", html)
            if 'name="' in tag
        }
        for name in fields:
            with self.subTest(field=name):
                tag = tags[name]
                self.assertIn('aria-invalid="true"', tag)
                described_by = re.search(r'aria-describedby="([^"]+)"', tag).group(1)
                self.assertIn(f"id_{name}_error", described_by.split())
                for target in described_by.split():
                    self.assertIn(f'id="{target}"', html)  # no dangling reference
        # Only the fields with errors are marked invalid.
        self.assertEqual(html.count('aria-invalid="true"'), len(fields))

    def test_filters_keep_the_help_text_and_add_the_error(self):
        class SampleForm(forms.Form):
            name = forms.CharField(
                widget=forms.TextInput(attrs={"aria-describedby": "id_name_help"})
            )

        template = Template(
            "{% load form_a11y %}{{ form.name|linked_to_errors }}{{ form.name|errors_with_id }}"
        )
        invalid = template.render(Context({"form": SampleForm(data={})}))
        valid = template.render(Context({"form": SampleForm(data={"name": "Dave"})}))

        self.assertIn('aria-invalid="true"', invalid)
        self.assertIn('aria-describedby="id_name_help id_name_error"', invalid)
        self.assertIn('<ul id="id_name_error" class="errorlist"><li>', invalid)
        self.assertNotIn("aria-invalid", valid)
        self.assertIn('aria-describedby="id_name_help"', valid)
        self.assertNotIn("errorlist", valid)

    def test_login(self):
        response = self.client.post(reverse("login"), {})

        self.assertErrorsLinked(response, ["identifier", "password"])

    def test_login_error_box_is_announced(self):
        response = self.client.post(
            reverse("login"), {"identifier": "pilota", "password": "sbagliata"}
        )

        self.assertContains(response, 'text-accent" role="alert">')

    def test_register(self):
        response = self.client.post(reverse("register"), {})

        self.assertErrorsLinked(
            response, ["username", "email", "password", "password2"]
        )

    def test_account_profile(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("account_profile"), {"username": ""})

        self.assertErrorsLinked(response, ["username"])

    def test_account_security(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("account_security"), {})

        self.assertErrorsLinked(
            response, ["old_password", "new_password1", "new_password2"]
        )

    def test_create_championship(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("create_championship"),
            {
                "name": "",
                "leagues-TOTAL_FORMS": "0",
                "leagues-INITIAL_FORMS": "0",
                "leagues-MIN_NUM_FORMS": "0",
                "leagues-MAX_NUM_FORMS": "1000",
            },
        )

        self.assertErrorsLinked(response, ["name"])

    def test_join_championship(self):
        championship = Championship.objects.create(name="Aperto", year=2026, is_private=False)
        League.objects.create(championship=championship, name="Serie A")
        League.objects.create(championship=championship, name="Serie B")
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("join_championship", args=[championship.id]),
            {"player_name": "", "league": ""},
        )

        self.assertErrorsLinked(response, ["player_name", "league"])


@override_settings(STORAGES=TEST_STORAGES)
class InviteAndJoinTests(TestCase):
    """F2, F3 e F4: iscrizione, link d'invito firmato, codice incollato a mano."""

    def setUp(self):
        self.client = Client()
        self.organizer = get_user_model().objects.create_user(
            username="capo",
            email="capo@example.com",
            password="password123",
        )
        self.guest = get_user_model().objects.create_user(
            username="ospite",
            email="ospite@example.com",
            password="password123",
        )

        # Public: these tests are about the join form; private championships
        # send a request instead (PrivateJoinPageTests).
        self.championship = Championship.objects.create(
            name="Campionato Invitato", year=2026, is_private=False
        )
        self.league_a = League.objects.create(
            championship=self.championship, name="Serie A"
        )
        self.league_b = League.objects.create(
            championship=self.championship, name="Serie B"
        )
        ChampionshipManager.objects.create(
            user=self.organizer, championship=self.championship
        )

        self.other_championship = Championship.objects.create(
            name="Altro Campionato", year=2026
        )
        self.other_league = League.objects.create(
            championship=self.other_championship, name="Lega Estranea"
        )

        self.join_url = reverse("join_championship", args=[self.championship.id])

    # --- F2 ---------------------------------------------------------------

    def test_join_page_lists_only_the_leagues_of_this_championship(self):
        self.client.force_login(self.guest)

        response = self.client.get(self.join_url)

        self.assertContains(response, "Serie A")
        self.assertContains(response, "Serie B")
        self.assertNotContains(response, "Lega Estranea")

    def test_join_page_shows_the_credit_net_of_the_cancelled_gp(self):
        # #161: 2 GP already cancelled -> 2000 - 2 x CANCELLED_GP_CREDIT
        self.championship.cancelled_gp_applied = 2
        self.championship.save(update_fields=["cancelled_gp_applied"])
        self.client.force_login(self.guest)

        response = self.client.get(self.join_url)

        self.assertContains(
            response, f"Parti con {2000 - 2 * rules.CANCELLED_GP_CREDIT} fantamilioni"
        )

    def test_join_creates_the_player_in_the_selected_league(self):
        self.client.force_login(self.guest)

        response = self.client.post(
            self.join_url, {"player_name": "Ospite", "league": self.league_b.id}
        )

        self.assertRedirects(
            response, reverse("championship_dashboard", args=[self.championship.id])
        )
        player = ChampionshipPlayer.objects.get(
            user=self.guest, championship=self.championship
        )
        self.assertEqual(player.league, self.league_b)

    def test_join_rejects_a_league_of_another_championship(self):
        self.client.force_login(self.guest)

        response = self.client.post(
            self.join_url, {"player_name": "Ospite", "league": self.other_league.id}
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_join_rejects_a_player_name_already_taken(self):
        ChampionshipPlayer.objects.create(
            user=self.organizer,
            championship=self.championship,
            league=self.league_a,
            player_name="Ospite",
        )
        self.client.force_login(self.guest)

        response = self.client.post(
            self.join_url, {"player_name": "Ospite", "league": self.league_a.id}
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_joining_twice_is_welcomed_instead_of_crashing(self):
        ChampionshipPlayer.objects.create(
            user=self.guest,
            championship=self.championship,
            league=self.league_a,
            player_name="Ospite",
        )
        self.client.force_login(self.guest)

        response = self.client.get(self.join_url)

        self.assertRedirects(
            response, reverse("championship_dashboard", args=[self.championship.id])
        )
        self.assertEqual(ChampionshipPlayer.objects.filter(user=self.guest).count(), 1)

    def test_join_requires_login_and_comes_back_after_it(self):
        response = self.client.get(self.join_url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.join_url}")

    # --- F3 ---------------------------------------------------------------

    def test_invite_link_leads_to_the_join_page(self):
        self.client.force_login(self.guest)
        token = invites.make_invite_token(self.championship)

        response = self.client.get(reverse("invite_accept", args=[token]))

        self.assertRedirects(response, self.join_url)

    def test_tampered_token_is_refused(self):
        self.client.force_login(self.guest)
        token = invites.make_invite_token(self.championship) + "x"

        response = self.client.get(reverse("invite_accept", args=[token]))

        self.assertRedirects(response, reverse("user_dashboard"))

    def test_expired_token_is_refused(self):
        self.client.force_login(self.guest)
        token = invites.make_invite_token(self.championship)

        with patch.object(invites, "INVITE_MAX_AGE", timedelta(seconds=-1)):
            response = self.client.get(reverse("invite_accept", args=[token]))

        self.assertRedirects(response, reverse("user_dashboard"))

    def test_invite_box_is_shown_only_to_managers(self):
        self.client.force_login(self.organizer)
        manager_response = self.client.get(
            reverse("championship_info", args=[self.championship.id])
        )
        self.assertContains(manager_response, "Invita i tuoi amici")

        self.client.force_login(self.guest)
        guest_response = self.client.get(
            reverse("championship_info", args=[self.championship.id])
        )
        self.assertNotContains(guest_response, "Invita i tuoi amici")

    # --- F4 ---------------------------------------------------------------

    def test_pasted_full_invite_url_is_accepted(self):
        self.client.force_login(self.guest)
        token = invites.make_invite_token(self.championship)
        pasted = f"https://fantaf1.example.com{reverse('invite_accept', args=[token])}"

        response = self.client.post(reverse("invite_redeem"), {"invite_code": pasted})

        self.assertRedirects(response, self.join_url)

    def test_pasted_bare_token_is_accepted(self):
        self.client.force_login(self.guest)
        token = invites.make_invite_token(self.championship)

        response = self.client.post(
            reverse("invite_redeem"), {"invite_code": f"  {token}  "}
        )

        self.assertRedirects(response, self.join_url)

    def test_empty_code_is_reported_without_crashing(self):
        self.client.force_login(self.guest)

        response = self.client.post(reverse("invite_redeem"), {"invite_code": "   "})

        self.assertRedirects(response, reverse("user_dashboard"))


@override_settings(STORAGES=TEST_STORAGES)
class ChampionshipManageTests(TestCase):
    """Manage tab (#70): players by league, reserved to managers, who can promote players."""

    def setUp(self):
        self.client = Client()
        User = get_user_model()
        self.manager = User.objects.create_user(
            username="capo", email="capo@example.com", password="password123"
        )
        self.player_user = User.objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )

        self.championship = Championship.objects.create(name="Gestita", year=2026)
        self.league_a = League.objects.create(championship=self.championship, name="Serie A")
        self.league_b = League.objects.create(championship=self.championship, name="Serie B")
        ChampionshipManager.objects.create(user=self.manager, championship=self.championship)
        ChampionshipPlayer.objects.create(
            user=self.manager,
            championship=self.championship,
            league=self.league_a,
            player_name="Capo",
        )
        self.player = ChampionshipPlayer.objects.create(
            user=self.player_user,
            championship=self.championship,
            league=self.league_b,
            player_name="Pilota",
        )

        self.players_url = reverse("championship_manage_players", args=[self.championship.id])
        self.info_url = reverse("championship_info", args=[self.championship.id])

    def promote_url(self, player):
        return reverse(
            "championship_promote_manager", args=[self.championship.id, player.id]
        )

    def is_manager(self, user):
        return ChampionshipManager.objects.filter(
            user=user, championship=self.championship
        ).exists()

    def test_manager_sees_players_grouped_by_league(self):
        self.client.force_login(self.manager)

        response = self.client.get(self.players_url)

        self.assertEqual(response.status_code, 200)
        leagues = {league.name: league.participants.all() for league in response.context["leagues"]}
        self.assertEqual([p.player_name for p in leagues["Serie A"]], ["Capo"])
        self.assertEqual([p.player_name for p in leagues["Serie B"]], ["Pilota"])
        self.assertContains(response, "Rendi manager")

    def test_players_page_does_not_scroll_sideways_on_phones(self):
        # #290: a plain one-column grid grows to the widest table's min-content
        # width, so the whole page scrolled sideways at 375 px. The column must
        # be minmax(0, 1fr) and the tables scroll inside their own wrapper.
        self.client.force_login(self.manager)

        response = self.client.get(self.players_url)

        self.assertContains(response, '<div class="grid grid-cols-1 gap-6">')
        self.assertNotContains(response, '<div class="overflow-x-auto">')
        self.assertContains(response, '<div class="relative overflow-x-auto">')

    def test_players_page_query_count_does_not_grow_with_players(self):
        self.client.force_login(self.manager)
        self.client.get(self.players_url)  # warm up session and caches

        with CaptureQueriesContext(connection) as before:
            self.client.get(self.players_url)
        for i in range(5):
            user = get_user_model().objects.create_user(
                username=f"extra{i}", email=f"extra{i}@example.com", password="password123"
            )
            ChampionshipPlayer.objects.create(
                user=user,
                championship=self.championship,
                league=self.league_b,
                player_name=f"Extra {i}",
            )
        with CaptureQueriesContext(connection) as after:
            self.client.get(self.players_url)

        self.assertEqual(len(after.captured_queries), len(before.captured_queries))

    def test_non_manager_is_sent_back_to_the_championship(self):
        self.client.force_login(self.player_user)

        response = self.client.get(self.players_url)

        self.assertRedirects(
            response, reverse("championship_dashboard", args=[self.championship.id])
        )

    def test_manage_tab_is_shown_only_to_managers(self):
        self.client.force_login(self.manager)
        self.assertContains(self.client.get(self.info_url), self.players_url)

        self.client.force_login(self.player_user)
        self.assertNotContains(self.client.get(self.info_url), self.players_url)

    def test_info_opens_the_rules_in_a_new_tab(self):
        # #332: il regolamento pubblico si apre in una nuova scheda, così il
        # campionato resta aperto in quella di partenza.
        self.client.force_login(self.player_user)

        response = self.client.get(self.info_url)

        self.assertContains(
            response,
            f'<a href="{reverse("game_rules")}" target="_blank" rel="noopener"',
        )
        self.assertContains(response, '<span aria-hidden="true">↗</span>')
        self.assertContains(
            response, '<span class="sr-only">(si apre in una nuova scheda)</span>'
        )

    def test_manager_promotes_a_player(self):
        self.client.force_login(self.manager)

        response = self.client.post(self.promote_url(self.player))

        self.assertRedirects(response, self.players_url)
        self.assertTrue(self.is_manager(self.player_user))

    def test_promoting_twice_does_not_duplicate_the_manager(self):
        self.client.force_login(self.manager)

        self.client.post(self.promote_url(self.player))
        self.client.post(self.promote_url(self.player))

        self.assertEqual(
            ChampionshipManager.objects.filter(
                user=self.player_user, championship=self.championship
            ).count(),
            1,
        )

    def test_non_manager_cannot_promote(self):
        self.client.force_login(self.player_user)

        self.client.post(self.promote_url(self.player))

        self.assertFalse(self.is_manager(self.player_user))

    def test_player_of_another_championship_cannot_be_promoted(self):
        other = Championship.objects.create(name="Altro", year=2026)
        stranger = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="estraneo", email="estraneo@example.com", password="password123"
            ),
            championship=other,
            league=League.objects.create(championship=other, name="Lega Estranea"),
            player_name="Estraneo",
        )
        self.client.force_login(self.manager)

        response = self.client.post(self.promote_url(stranger))

        self.assertEqual(response.status_code, 404)
        self.assertFalse(self.is_manager(stranger.user))

    def test_promote_refuses_get(self):
        self.client.force_login(self.manager)

        response = self.client.get(self.promote_url(self.player))

        self.assertEqual(response.status_code, 405)
        self.assertFalse(self.is_manager(self.player_user))

    def demote_url(self, player):
        return reverse(
            "championship_demote_manager", args=[self.championship.id, player.id]
        )

    def test_manager_demotes_another_manager(self):
        ChampionshipManager.objects.create(user=self.player_user, championship=self.championship)
        self.client.force_login(self.manager)

        response = self.client.post(self.demote_url(self.player))

        self.assertRedirects(response, self.players_url)
        self.assertFalse(self.is_manager(self.player_user))
        self.assertTrue(self.is_manager(self.manager))

    def test_manager_can_step_down_and_loses_the_page(self):
        ChampionshipManager.objects.create(user=self.player_user, championship=self.championship)
        me = ChampionshipPlayer.objects.get(user=self.manager, championship=self.championship)
        self.client.force_login(self.manager)

        response = self.client.post(self.demote_url(me))

        self.assertRedirects(
            response,
            reverse("championship_dashboard", args=[self.championship.id]),
            fetch_redirect_response=False,
        )
        self.assertFalse(self.is_manager(self.manager))

    def test_last_manager_cannot_step_down(self):
        me = ChampionshipPlayer.objects.get(user=self.manager, championship=self.championship)
        self.client.force_login(self.manager)

        self.client.post(self.demote_url(me))

        self.assertTrue(self.is_manager(self.manager))

    def test_remove_button_is_hidden_for_the_last_manager(self):
        self.client.force_login(self.manager)

        self.assertNotContains(self.client.get(self.players_url), "Togli ruolo")

    def test_non_manager_cannot_demote(self):
        ChampionshipManager.objects.create(user=self.player_user, championship=self.championship)
        stranger = get_user_model().objects.create_user(
            username="intruso", email="intruso@example.com", password="password123"
        )
        self.client.force_login(stranger)

        self.client.post(
            self.demote_url(
                ChampionshipPlayer.objects.get(user=self.manager, championship=self.championship)
            )
        )

        self.assertTrue(self.is_manager(self.manager))


@override_settings(STORAGES=TEST_STORAGES)
class RegularQualifyingPickerTests(TestCase):
    """La griglia della qualifica regular segue il roster del weekend e il
    limite di scelte per scuderia definiti dal backend."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="pole-hunter",
            email="pole@example.com",
            password="password123",
        )
        self.client.force_login(self.user)

        self.championship = Championship.objects.create(name="Pole Cup", year=2026)
        league = League.objects.create(championship=self.championship, name="Lega")
        self.player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=league,
            player_name="Pole Hunter",
        )

        circuit = Circuit.objects.create(
            name="Imola", country="Italy", location="Imola", api_id="circuit-imola"
        )
        self.full_team = Team.objects.create(
            name="Scuderia Piena",
            short_name="SPI",
            api_id="team-full",
            nationality="IT",
        )
        other_team = Team.objects.create(
            name="Scuderia Libera",
            short_name="SLI",
            api_id="team-free",
            nationality="IT",
        )

        def driver(code, number, team):
            return Driver.objects.create(
                first_name=code,
                last_name=f"Pilota{code}",
                number=number,
                short_name=code,
                team=team,
                season=2026,
                api_id=f"drv-{code.lower()}",
            )

        used_1 = driver("US1", 1, self.full_team)
        used_2 = driver("US2", 2, self.full_team)
        self.third_seat = driver("TRD", 3, self.full_team)
        self.free_driver = driver("FRE", 4, other_team)
        self.not_racing = driver("RES", 5, other_team)

        # Due qualifiche già giocate con i due titolari della scuderia piena
        for round_number, used in ((1, used_1), (2, used_2)):
            past_weekend = Weekend.objects.create(
                circuit=circuit,
                event_name=f"GP {round_number}",
                round_number=round_number,
                season=2026,
                weekend_type="regular",
            )
            PlayerQualifyingChoice.objects.create(
                player=self.player,
                qualifying=Qualifying.objects.create(
                    weekend=past_weekend, type="regular"
                ),
                driver=used,
            )

        self.weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Imola",
            round_number=3,
            season=2026,
            weekend_type="regular",
            qualifying_start=timezone.now() + timedelta(days=1),
        )
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        for racing in (self.third_seat, self.free_driver):
            WeekendParticipant.objects.create(
                weekend=self.weekend, driver=racing, team=racing.team
            )

        self.url = reverse(
            "race_qualifying_choice",
            args=[self.championship.id, self.weekend.id, self.qualifying.id],
        )

    def test_grid_shows_only_weekend_participants(self):
        response = self.client.get(self.url)

        drivers = response.context["drivers"]
        self.assertEqual(
            {d.id for d in drivers}, {self.third_seat.id, self.free_driver.id}
        )
        self.assertNotContains(response, "PilotaRES")

    def test_driver_of_a_team_at_the_limit_is_locked_with_the_reason(self):
        response = self.client.get(self.url)

        drivers = {d.id: d for d in response.context["drivers"]}
        self.assertEqual(
            drivers[self.third_seat.id].locked_reason, "scuderia già scelta 2 volte"
        )
        self.assertIsNone(drivers[self.free_driver.id].locked_reason)
        self.assertContains(response, "al massimo 2 volte")

    def test_post_refuses_a_driver_of_a_team_at_the_limit(self):
        self.client.post(self.url, {"driver": self.third_seat.id})

        self.assertFalse(
            PlayerQualifyingChoice.objects.filter(
                player=self.player, qualifying=self.qualifying
            ).exists()
        )

    def test_post_accepts_a_participant_of_a_free_team(self):
        self.client.post(self.url, {"driver": self.free_driver.id})

        choice = PlayerQualifyingChoice.objects.get(
            player=self.player, qualifying=self.qualifying
        )
        self.assertEqual(choice.driver, self.free_driver)


class WeekendPagesFixture:
    """Stagione minima per aprire ogni pagina: un weekend regular e uno sprint,
    con sessioni, roster, griglia e risultati, più un campionato con un giocatore."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="giocatore", email="giocatore@example.com", password="password123"
        )
        # Ha un account ma non gioca nel campionato (#58).
        self.outsider = get_user_model().objects.create_user(
            username="spettatore", email="spettatore@example.com", password="password123"
        )

        self.championship = Championship.objects.create(name="Smoke Cup", year=2026)
        self.league = League.objects.create(championship=self.championship, name="Lega")
        # Senza il giocatore: la pagina di iscrizione si apre invece di rimandare al campionato.
        # Next season: the 2026 weekends below would have closed enrollment (#148).
        self.open_championship = Championship.objects.create(
            name="Open Cup", year=2027, is_private=False
        )
        League.objects.create(championship=self.open_championship, name="Lega Aperta")
        ChampionshipManager.objects.create(
            user=self.user, championship=self.championship
        )
        ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=self.league,
            player_name="Giocatore",
        )

        circuit = Circuit.objects.create(
            name="Monza", country="Italy", location="Monza", api_id="circuit-monza"
        )
        team = Team.objects.create(
            name="Scuderia Smoke",
            short_name="SMK",
            api_id="team-smoke",
            nationality="IT",
        )
        drivers = [
            Driver.objects.create(
                first_name=f"Pilota{n}",
                last_name=f"Smoke{n}",
                number=n,
                short_name=f"SM{n}",
                team=team,
                season=2026,
                api_id=f"drv-smoke-{n}",
            )
            for n in (1, 2)
        ]

        future = timezone.now() + timedelta(days=7)
        self.regular_weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Regular",
            round_number=1,
            season=2026,
            weekend_type="regular",
            qualifying_start=future,
            race_start=future + timedelta(days=1),
        )
        self.sprint_weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Sprint",
            round_number=2,
            season=2026,
            weekend_type="sprint",
            sprint_qualifying_start=future + timedelta(days=7),
            sprint_start=future + timedelta(days=8),
            qualifying_start=future + timedelta(days=8),
            race_start=future + timedelta(days=9),
        )
        self.regular_qualifying = Qualifying.objects.create(
            weekend=self.regular_weekend, type="regular"
        )
        self.regular_race = Race.objects.create(
            weekend=self.regular_weekend, type="regular"
        )
        self.sprint_qualifying = Qualifying.objects.create(
            weekend=self.sprint_weekend, type="sprint"
        )
        self.sprint_race = Race.objects.create(
            weekend=self.sprint_weekend, type="sprint"
        )
        self.sprint_weekend_qualifying = Qualifying.objects.create(
            weekend=self.sprint_weekend, type="regular"
        )
        Race.objects.create(weekend=self.sprint_weekend, type="regular")

        for weekend in (self.regular_weekend, self.sprint_weekend):
            for driver in drivers:
                WeekendParticipant.objects.create(
                    weekend=weekend, driver=driver, team=team
                )
        # Classifica della qualifica del sabato: la pagina dei risultati (#195)
        # si apre senza aspettare il via.
        for position, driver in enumerate(drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=self.regular_qualifying,
                driver=driver,
                position=position,
                q1_position=position,
                q1_time=timedelta(minutes=1, seconds=20 + position, milliseconds=123),
            )
        # Classifica delle Qualifiche Sprint (#197), per lo stesso motivo.
        for position, driver in enumerate(drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=self.sprint_qualifying,
                driver=driver,
                position=position,
                q1_position=position,
                q1_time=timedelta(minutes=1, seconds=30 + position, milliseconds=456),
            )
        for race in (self.regular_race, self.sprint_race):
            for position, driver in enumerate(drivers, start=1):
                RaceStartingGrid.objects.create(
                    race=race, driver=driver, position=position
                )
                RaceResult.objects.create(
                    race=race,
                    driver=driver,
                    position=position,
                    status="Finished",
                    starting_grid=position,
                )

    def pages(self):
        """Rotta -> args delle pagine che si aprono con una GET e rispondono 200."""
        c = self.championship.id
        rw, sw = self.regular_weekend.id, self.sprint_weekend.id
        return {
            "account": [],
            "account_profile": [],
            "account_security": [],
            "user_dashboard": [],
            "create_championship": [],
            "join_championship": [self.open_championship.id],
            "championship_search": [],
            "championship_dashboard": [c],
            "championship_next_weekend": [c],
            "championship_my_choices": [c],
            "championship_calendar": [c],
            "championship_league_standings": [c],
            "championship_general_standings": [c],
            "championship_qualifying_standings": [c],
            "championship_sprint_standings": [c],
            "championship_info": [c],
            "championship_manage_players": [c],
            "championship_leave": [c],
            "weekend_details": [c, rw],
            "sprint_race_qualifying_choice": [c, sw, self.sprint_qualifying.id],
            "race_qualifying_choice": [c, rw, self.regular_qualifying.id],
            "race_qualifying_multi_choice": [c, sw, self.sprint_weekend_qualifying.id],
            "sprint_race_choice": [c, sw, self.sprint_race.id],
            "regular_race_choice": [c, rw, self.regular_race.id],
            "sprint_race_results": [c, sw, self.sprint_race.id],
            "regular_race_results": [c, rw, self.regular_race.id],
            "race_qualifying_results": [c, rw, self.regular_qualifying.id],
            "sprint_race_qualifying_results": [c, sw, self.sprint_qualifying.id],
            "regular_race_all_choices": [c, rw, self.regular_race.id],
            "sprint_race_all_choices": [c, sw, self.sprint_race.id],
            "race_qualifying_all_choices": [c, rw, self.regular_qualifying.id],
            "weekend_all_choices": [c, rw],
        }


class PublicChampionshipMixin:
    """Il campionato del fixture nasce privato, e un privato lo vedono solo i
    suoi giocatori e manager (#50): le classi che provano chi non è iscritto
    lo rendono pubblico, l'unico caso in cui quelle pagine si aprono ancora."""

    def setUp(self):
        super().setUp()
        self.championship.is_private = False
        self.championship.save(update_fields=["is_private"])


@override_settings(STORAGES=TEST_STORAGES)
class PrivateChampionshipVisibilityTests(WeekendPagesFixture, TestCase):
    """#50: un campionato privato lo vedono solo i suoi giocatori e i suoi
    manager, anche quelli che non giocano; gli altri tornano a I miei
    campionati con un messaggio. I pubblici restano come prima."""

    CHOICE_PAGES = (
        "sprint_race_qualifying_choice",
        "race_qualifying_choice",
        "race_qualifying_multi_choice",
        "sprint_race_choice",
        "regular_race_choice",
    )

    def championship_pages(self):
        return {
            name: args
            for name, args in self.pages().items()
            if args[:1] == [self.championship.id]
        }

    def _new_user(self, username):
        return get_user_model().objects.create_user(
            username=username, email=f"{username}@example.com", password="password123"
        )

    def test_outsiders_go_back_to_their_championships(self):
        self.assertTrue(self.championship.is_private)
        self.client.force_login(self.outsider)

        for name, args in self.championship_pages().items():
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=args), follow=True)

                self.assertRedirects(response, reverse("user_dashboard"))
                self.assertContains(
                    response,
                    "«Smoke Cup» è privato: lo vedono solo i suoi giocatori "
                    "e i suoi manager.",
                )

    def test_outsiders_cannot_post_either(self):
        player = ChampionshipPlayer.objects.create(
            user=self._new_user("pilota"),
            championship=self.championship,
            league=self.league,
            player_name="Pilota",
        )
        self.client.force_login(self.outsider)
        urls = (
            reverse("regular_race_choice", args=self.pages()["regular_race_choice"]),
            reverse("championship_promote_manager", args=[self.championship.id, player.id]),
        )

        for url in urls:
            with self.subTest(url=url):
                response = self.client.post(url, {})

                self.assertRedirects(
                    response, reverse("user_dashboard"), fetch_redirect_response=False
                )
        self.assertFalse(PlayerRaceChoice.objects.exists())
        self.assertFalse(ChampionshipManager.objects.filter(user=player.user).exists())

    def test_pending_request_gets_its_own_message(self):
        # Diretta e non dal servizio: le iscrizioni al fixture del 2026 sono chiuse.
        ChampionshipJoinRequest.objects.create(
            user=self.outsider, championship=self.championship, player_name="Spettatore"
        )
        self.client.force_login(self.outsider)

        response = self.client.get(
            reverse("championship_info", args=[self.championship.id]), follow=True
        )

        self.assertRedirects(response, reverse("user_dashboard"))
        self.assertContains(
            response, "La tua richiesta per «Smoke Cup» è in attesa del manager."
        )
        self.assertNotContains(response, "è privato")

    def test_players_see_the_pages_as_before(self):
        user = self._new_user("pilota")
        ChampionshipPlayer.objects.create(
            user=user, championship=self.championship, league=self.league, player_name="Pilota"
        )
        self.client.force_login(user)

        for name, args in self.championship_pages().items():
            if name == "championship_manage_players":  # riservata ai manager
                continue
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=args))

                self.assertEqual(response.status_code, 200)

    def test_managers_who_do_not_play_see_the_pages_as_before(self):
        manager = self._new_user("direttore")
        ChampionshipManager.objects.create(user=manager, championship=self.championship)
        self.client.force_login(manager)

        for name, args in self.championship_pages().items():
            # Le scelte e la disiscrizione servono solo a chi gioca.
            if name in self.CHOICE_PAGES or name == "championship_leave":
                continue
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=args))

                self.assertEqual(response.status_code, 200)

    def test_public_championships_are_unchanged(self):
        self.championship.is_private = False
        self.championship.save(update_fields=["is_private"])
        self.client.force_login(self.outsider)
        pages = self.pages()

        for name in (
            "championship_dashboard",
            "championship_calendar",
            "championship_league_standings",
            "championship_info",
            "weekend_details",
            "regular_race_results",
            "race_qualifying_results",
        ):
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=pages[name]))

                self.assertEqual(response.status_code, 200)

        # Le scelte di tutti restano di giocatori e manager.
        response = self.client.get(
            reverse("weekend_all_choices", args=pages["weekend_all_choices"])
        )
        self.assertRedirects(
            response,
            reverse("championship_dashboard", args=[self.championship.id]),
            fetch_redirect_response=False,
        )

    def test_join_page_of_a_private_championship_still_opens(self):
        # Next season: enrollment is still open (#148).
        private = Championship.objects.create(name="Privato 2027", year=2027)
        League.objects.create(championship=private, name="Lega Privata")
        self.client.force_login(self.outsider)

        response = self.client.get(reverse("join_championship", args=[private.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_request"])

    def test_anonymous_users_still_go_to_the_login(self):
        url = reverse("championship_info", args=[self.championship.id])

        response = self.client.get(url)

        self.assertRedirects(
            response, f"{reverse('login')}?next={url}", fetch_redirect_response=False
        )

    def test_missing_championship_is_not_found(self):
        self.client.force_login(self.outsider)

        response = self.client.get(reverse("championship_info", args=[999]))

        self.assertEqual(response.status_code, 404)

    def test_every_championship_page_checks_the_access(self):
        """Una pagina nuova con championship_id non resta aperta per dimenticanza.
        Fuori: l'iscrizione, da cui passa la richiesta di accesso, e i rimandi
        dei vecchi indirizzi, che portano a una pagina già controllata."""
        for pattern in fanta_urls.urlpatterns:
            if "championship_id" not in str(pattern.pattern):
                continue
            if pattern.name == "join_championship":
                continue
            if getattr(pattern.callback, "view_class", None) is RedirectView:
                continue
            with self.subTest(route=pattern.name):
                self.assertTrue(
                    getattr(pattern.callback, "championship_visible", False)
                )


@override_settings(STORAGES=TEST_STORAGES)
class PageSmokeTests(WeekendPagesFixture, TestCase):
    """Rete di sicurezza per i refactoring (#53): ogni rotta si apre senza errori."""

    # Pagine aperte anche senza login.
    PUBLIC_PAGES = {
        "home",
        "game",
        "game_rules",
        "game_faq",
        "f1_drivers_standings",
        "login",
        "register",
        "about",
        "privacy",
        "terms",
    }
    # Azioni, non pagine: hanno i loro test (InviteAndJoinTests, LoginNextRedirectTests,
    # ChampionshipManageTests, ManageJoinRequestViewsTests, GoogleSignInTests).
    ACTIONS = {
        "logout",
        "google_login",
        "google_callback",
        "google_signup",
        "invite_redeem",
        "invite_accept",
        "championship_promote_manager",
        "championship_demote_manager",
        "championship_accept_join_request",
        "championship_reject_join_request",
    }
    # Indirizzi vecchi rimandati ai nuovi (#89): li prova LegacyUrlRedirectTests.
    LEGACY_REDIRECTS = {
        "legacy_user_dashboard",
        "legacy_championship_dashboard",
        "legacy_invite_accept",
    }
    # Pagine pubbliche con argomenti (#134): rotta -> args nel fixture.
    PUBLIC_PAGES_WITH_ARGS = {"f1_race_results": [2026, 1]}
    # File cercati nella radice del sito (#296): li prova SiteIconsTests.
    ROOT_FILES = {"favicon"}

    def test_every_route_is_covered(self):
        routes = {p.name for p in fanta_urls.urlpatterns}

        self.assertEqual(
            routes,
            set(self.pages())
            | self.PUBLIC_PAGES
            | self.ACTIONS
            | self.LEGACY_REDIRECTS
            | set(self.PUBLIC_PAGES_WITH_ARGS)
            | self.ROOT_FILES,
        )

    def test_public_pages_with_arguments_open_for_anonymous_users(self):
        for name, args in self.PUBLIC_PAGES_WITH_ARGS.items():
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, 200)

    def test_public_pages_open_for_anonymous_users(self):
        for name in self.PUBLIC_PAGES:
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_every_page_opens_for_an_enrolled_player(self):
        self.client.force_login(self.user)

        for name, args in self.pages().items():
            with self.subTest(route=name):
                self.assertEqual(
                    self.client.get(reverse(name, args=args)).status_code, 200
                )

    def test_game_page_opens_for_a_logged_in_user(self):
        # A differenza di home, /game/ non rimanda alla dashboard chi è autenticato.
        self.client.force_login(self.user)

        self.assertEqual(self.client.get(reverse("game")).status_code, 200)

    def test_protected_pages_redirect_anonymous_users_to_login(self):
        for name, args in self.pages().items():
            url = reverse(name, args=args)
            with self.subTest(route=name):
                self.assertRedirects(
                    self.client.get(url),
                    f"{reverse('login')}?next={url}",
                    fetch_redirect_response=False,
                )


@override_settings(STORAGES=TEST_STORAGES)
class NotEnrolledWeekendPagesTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """Chi non gioca il campionato (es. un manager che non partecipa) non deve
    prendere un 500 sulle pagine del weekend (#58)."""

    CHOICE_PAGES = (
        "sprint_race_qualifying_choice",
        "race_qualifying_choice",
        "race_qualifying_multi_choice",
        "sprint_race_choice",
        "regular_race_choice",
    )

    def setUp(self):
        super().setUp()
        self.client.force_login(self.outsider)

    def test_choice_pages_redirect_to_the_weekend_with_a_message(self):
        pages = self.pages()
        for name in self.CHOICE_PAGES:
            championship_id, weekend_id, _ = pages[name]
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=pages[name]), follow=True)

                self.assertRedirects(
                    response,
                    reverse("weekend_details", args=[championship_id, weekend_id]),
                )
                self.assertContains(response, "Non sei iscritto")

    def test_choice_pages_refuse_a_post(self):
        url = reverse("regular_race_choice", args=self.pages()["regular_race_choice"])

        response = self.client.post(url, {})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(PlayerRaceChoice.objects.exists())

    def test_results_page_shows_the_classification_without_the_player_panel(self):
        for name in ("sprint_race_results", "regular_race_results"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=self.pages()[name]))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Smoke1")
                self.assertNotContains(response, "La tua gara")

    def test_weekend_detail_hides_the_choice_buttons(self):
        url = reverse("weekend_details", args=self.pages()["weekend_details"])

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Scegli")
        self.assertNotContains(response, "Da scegliere")

    def test_weekend_detail_still_shows_the_choice_buttons_to_players(self):
        self.client.force_login(self.user)
        url = reverse("weekend_details", args=self.pages()["weekend_details"])

        self.assertContains(self.client.get(url), "Scegli")


@override_settings(STORAGES=TEST_STORAGES)
class ItalianDatesTests(WeekendPagesFixture, TestCase):
    """Le pagine mostrano date in italiano e in ora italiana, il DB resta in UTC (#91)."""

    def test_weekend_page_shows_italian_names_and_rome_time(self):
        # Luglio: ora legale, Roma è UTC+2.
        self.regular_weekend.qualifying_start = datetime(
            2026, 7, 4, 13, 0, tzinfo=dt_timezone.utc
        )
        self.regular_weekend.race_start = datetime(
            2026, 7, 5, 13, 0, tzinfo=dt_timezone.utc
        )
        self.regular_weekend.save()
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                "weekend_details", args=[self.championship.id, self.regular_weekend.id]
            )
        )

        self.assertContains(response, "5 luglio 2026")
        self.assertContains(response, "Sab 4 Lug · 15:00")
        self.assertContains(response, "Dom 5 Lug · 15:00")

    def test_next_weekend_countdown_is_in_italian(self):
        # La fixture fa partire il primo weekend fra 7 giorni.
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        # timeuntil separa numero e unità con uno spazio non divisibile.
        self.assertContains(response, "fra 6 giorni")

    def test_form_errors_are_in_italian(self):
        response = self.client.post(reverse("register"), {})

        self.assertContains(response, "Questo campo è obbligatorio.")


class EventProcessingServiceTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        circuit = Circuit.objects.create(
            name="Monza",
            country="Italy",
            location="Monza",
            api_id="circuit-monza",
        )
        self.weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="Italian GP",
            round_number=14,
            season=2026,
            weekend_type="sprint",
        )
        self.sprint_qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="sprint"
        )
        self.sprint_race = Race.objects.create(weekend=self.weekend, type="sprint")
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        self.race = Race.objects.create(weekend=self.weekend, type="regular")

    def _status(self, *, event, status=Status.PENDING, hours_ago=1, attempts=0):
        field = "race" if isinstance(event, Race) else "qualifying"
        return EventProcessingStatus.objects.create(
            **{field: event},
            status=status,
            eligible_after=self.now - timedelta(hours=hours_ago),
            attempts=attempts,
        )

    def test_eligible_statuses_filters_by_status_and_date_in_chronological_order(self):
        self._status(event=self.sprint_race, status=Status.PROCESSED, hours_ago=4)
        race_status = self._status(
            event=self.race, status=Status.WAITING_FOR_RESULTS, hours_ago=2
        )
        qualifying_status = self._status(event=self.qualifying, hours_ago=3)
        self._status(event=self.sprint_qualifying, hours_ago=-1)

        self.assertEqual(
            list(ep.eligible_events(self.now)),
            [qualifying_status, race_status],
        )

    def test_qualifying_ready_requires_processed_qualifying_of_same_type(self):
        qualifying_status = self._status(event=self.qualifying)

        self.assertFalse(ep.qualifying_ready(self.race))

        qualifying_status.status = Status.PROCESSED
        qualifying_status.save(update_fields=["status"])
        self.assertTrue(ep.qualifying_ready(self.race))
        self.assertFalse(ep.qualifying_ready(self.sprint_race))

    def test_mark_waiting_never_turns_into_error(self):
        # An event resumed after an ERROR may already have many attempts
        event_status = self._status(event=self.race, status=Status.ERROR, attempts=32)

        result = ep.mark(event_status, status=Status.WAITING_FOR_RESULTS, now=self.now)
        event_status.refresh_from_db()
        self.assertEqual(result, Status.WAITING_FOR_RESULTS)
        self.assertEqual(event_status.status, Status.WAITING_FOR_RESULTS)
        self.assertEqual(event_status.attempts, 33)
        self.assertEqual(event_status.last_attempt_at, self.now)
        self.assertEqual(event_status.last_error, "")

    def test_mark_records_error_and_processed(self):
        event_status = self._status(event=self.qualifying, attempts=5)

        ep.mark(event_status, status=Status.ERROR, now=self.now, error="boom")
        event_status.refresh_from_db()
        self.assertEqual(event_status.status, Status.ERROR)
        self.assertEqual(event_status.last_error, "boom")
        self.assertEqual(event_status.attempts, 6)

        ep.mark(event_status, status=Status.PROCESSED, now=self.now)
        event_status.refresh_from_db()
        self.assertEqual(event_status.status, Status.PROCESSED)
        self.assertEqual(event_status.last_error, "")

    def _next_pair(self):
        out = StringIO()
        call_command("next_pair_events", stdout=out)
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def test_next_pair_events_returns_oldest_unprocessed_pair(self):
        self._status(event=self.sprint_qualifying, status=Status.PROCESSED, hours_ago=30)
        self._status(event=self.sprint_race, status=Status.PROCESSED, hours_ago=20)
        quali = self._status(event=self.qualifying, status=Status.ERROR, hours_ago=10)
        # race still in the future: the planner must see it to wait for it
        race = self._status(event=self.race, hours_ago=-12)

        pair = self._next_pair()

        self.assertEqual(pair["qualifying"]["status_id"], quali.id)
        self.assertEqual(pair["qualifying"]["status"], Status.ERROR)
        self.assertEqual(pair["race"]["status_id"], race.id)
        self.assertEqual(pair["race"]["type"], "regular")

    def test_next_pair_events_exits_99_when_everything_is_processed(self):
        self._status(event=self.qualifying, status=Status.PROCESSED)
        self._status(event=self.race, status=Status.PROCESSED)

        with self.assertRaises(CommandError) as ctx:
            call_command("next_pair_events", stdout=StringIO())
        self.assertEqual(ctx.exception.returncode, 99)

    def test_cancelled_weekend_is_never_planned_nor_processed(self):
        # #161: no results will ever come, the DAG must not wait for them
        self._status(event=self.qualifying, hours_ago=2)
        self._status(event=self.race)
        self.weekend.deleted_at = self.now
        self.weekend.save(update_fields=["deleted_at"])

        self.assertEqual(list(ep.eligible_events(self.now)), [])
        with self.assertRaises(CommandError) as ctx:
            call_command("next_pair_events", stdout=StringIO())
        self.assertEqual(ctx.exception.returncode, 99)


class InsertSprintQualifyingResultTests(TestCase):
    COMMAND = "fantaApp.management.commands.insert_quali_result"

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Marina Bay", country="Singapore", location="Singapore", api_id="marina_bay"
        )
        weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="Singapore GP",
            round_number=17,
            season=2026,
            weekend_type="sprint",
        )
        Qualifying.objects.create(weekend=weekend, type="sprint")

    def _run(self):
        call_command(
            "insert_quali_result", season=2026, round=17, type="sprint", stdout=StringIO()
        )

    def test_sprint_asks_openf1_for_sprint_qualifying(self):
        with patch(f"{self.COMMAND}.get_qualifying_result", return_value=[]) as get:
            self._run()
        self.assertEqual(get.call_args.args[1], "Sprint Qualifying")

    def test_sprint_not_available_means_retry_later(self):
        from .services.sources.base import ResultsNotAvailable

        with patch(f"{self.COMMAND}.get_qualifying_result", side_effect=ResultsNotAvailable):
            with self.assertRaises(CommandError) as ctx:
                self._run()
        self.assertEqual(ctx.exception.returncode, 3)


class OpenF1RaceResultTests(TestCase):
    """Shape of OpenF1 session_result/laps rows, as seen for Singapore 2026."""

    SOURCE = "fantaApp.services.sources.openF1Source"
    FLAGS = {"dnf": False, "dns": False, "dsq": False}
    SESSION_RESULT = [
        {"position": 1, "driver_number": 3, "points": 25.0, **FLAGS, "gap_to_leader": 0},
        {"position": 2, "driver_number": 11, "points": 0.0, **FLAGS, "gap_to_leader": "+1 LAP"},
        {"position": 3, "driver_number": 23, "points": 0.0, **FLAGS, "dnf": True, "gap_to_leader": None},
        {"position": None, "driver_number": 18, "points": 0.0, **FLAGS, "dnf": True, "gap_to_leader": None},
        {"position": None, "driver_number": 5, "points": 0.0, **FLAGS, "dsq": True, "gap_to_leader": None},
    ]
    LAPS = [
        {"driver_number": 3, "lap_number": 1, "lap_duration": None},
        {"driver_number": 3, "lap_number": 2, "lap_duration": 95.5},
        {"driver_number": 3, "lap_number": 3, "lap_duration": 94.25},
    ]

    def test_maps_positions_status_and_fastest_lap(self):
        from .services.sources import openF1Source

        rows = {"session_result": self.SESSION_RESULT, "laps": self.LAPS}
        with patch(f"{self.SOURCE}._session_key", return_value=1), \
             patch(f"{self.SOURCE}._fetch", side_effect=lambda endpoint, _: [dict(r) for r in rows[endpoint]]):
            results = openF1Source.get_race_result(2026, "Race", None)

        self.assertEqual(
            [(r["driver_number"], r["position"], r["status"]) for r in results],
            [(3, 1, "Finished"), (11, 2, "Lapped"), (23, 3, "Retired"), (18, 4, "Retired"), (5, 5, "Disqualified")],
        )
        self.assertEqual(results[0]["points"], 25)
        self.assertEqual((results[0]["best_lap"], results[0]["fast_lap"]), (3, timedelta(seconds=94.25)))
        self.assertIsNone(results[1]["fast_lap"])


class LegacyUrlRedirectTests(TestCase):
    """#89: gli indirizzi vecchi rimasti in segnalibri e chat portano alle pagine nuove."""

    def test_old_paths_redirect_to_the_new_ones(self):
        cases = {
            "/dashboard/account/": reverse("user_dashboard"),
            "/dashboard/championships/7/": reverse("championship_dashboard", args=[7]),
            "/campionati/invito/abc123/": reverse("invite_accept", args=["abc123"]),
        }
        for old, new in cases.items():
            with self.subTest(old=old):
                self.assertRedirects(
                    self.client.get(old),
                    new,
                    status_code=301,
                    fetch_redirect_response=False,
                )

    def test_new_paths_are_in_english(self):
        self.assertEqual(reverse("user_dashboard"), "/championships/")
        self.assertEqual(
            reverse("championship_league_standings", args=[7]),
            "/championships/7/standings/league/",
        )
        self.assertEqual(
            reverse("weekend_details", args=[7, 3]), "/championships/7/weekends/3/"
        )


@override_settings(STORAGES=TEST_STORAGES)
class GameRulesPageTests(WeekendPagesFixture, TestCase):
    """#81, #230: il regolamento è una pagina pubblica del gioco, letta da
    rules.py; la scheda Info del campionato porta lì."""

    def test_open_to_everyone_with_the_tables(self):
        response = self.client.get(reverse("game_rules"))

        self.assertContains(response, "Regolamento")
        self.assertContains(response, 'id="qualifiche-classico"')
        self.assertContains(response, 'href="#costi"')
        self.assertContains(
            response, f"Ogni giocatore ha {rules.STARTING_CREDIT} fantamilioni"
        )

    def test_numbers_come_from_the_rules(self):
        from .services import rules

        with patch.object(rules, "PUPILLO_DISCOUNT_STEP", 7), patch.object(
            rules, "CANCELLED_GP_CREDIT", 60
        ), patch.dict(rules.MULTI_CHOICE_SLOT_SIZES, {"q1_pass": 9}):
            response = self.client.get(reverse("game_rules"))

        self.assertContains(response, "sconta 7 fantamilioni")
        self.assertContains(response, "si tolgono 60")
        self.assertContains(response, "Si pronosticano 9 piloti che passano il Q1")

    def test_championship_info_links_to_the_rules(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_info", args=[self.championship.id])
        )

        self.assertContains(response, f'href="{reverse("game_rules")}"')
        self.assertNotContains(response, "Costo dei piloti")
        self.assertNotIn("rulebook", response.context)

    def test_grand_prix_points_keep_the_decimals(self):
        """#375: i punti del Gran Premio tengono i decimali (#273)."""
        response = self.client.get(reverse("game_rules"))

        self.assertContains(
            response,
            "I punti tengono i decimali: 33 × 1,2 = 39,6, senza arrotondamenti.",
        )
        self.assertNotContains(response, "per eccesso")


@override_settings(STORAGES=TEST_STORAGES)
class GameFaqPageTests(TestCase):
    """#229: domande frequenti pubbliche, con i numeri del regolamento e i link
    alle sue sezioni."""

    def test_open_to_everyone_with_links_to_the_rules(self):
        response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "Domande frequenti")
        for anchor in ("weekend", "costi", "pupillo", "qualifiche-sprint"):
            self.assertContains(response, f'href="{reverse("game_rules")}#{anchor}"')
        self.assertContains(response, 'id="penalita"')
        # Qualifica del sabato: grazia e pilota bruciato (#153), diversa dal GP (#154).
        self.assertContains(response, "«bruciato»")

    def test_numbers_come_from_the_rules(self):
        from .services import rules

        with patch.object(rules, "PUPILLO_DISCOUNT_STEP", 7), patch.dict(
            rules.COST_BY_STANDINGS_POSITION, {1: 99}
        ):
            response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "scende di 7 FM")
        self.assertContains(response, "99 FM per il primo")

    def test_tips_follow_the_rules(self):
        """#260: il gruppo Consigli prende i numeri dalle tabelle del regolamento."""
        from .services import rules

        response = self.client.get(reverse("game_faq"))
        self.assertContains(response, 'href="#consigli"')
        self.assertContains(response, 'id="consigli"')
        self.assertContains(response, "circa 83 FM a")
        self.assertContains(response, "Il top da 170 FM")
        self.assertContains(response, "dalla posizione 7 in su")

        with patch.dict(rules.REGULAR_RACE_COST_BY_GRID_POSITION, {1: 150}), patch.dict(
            rules.SPRINT_RACE_COST_BY_GRID_POSITION, {1: 70}
        ):
            response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "Il top da 180 FM")
        self.assertContains(response, "la pole costa 70 FM")


@override_settings(STORAGES=TEST_STORAGES)
class SprintQualifyingWordingTests(TestCase):
    """#319: regolamento e domande frequenti usano il nome del glossario,
    «Qualifiche Sprint», e non «shootout»."""

    def test_no_shootout_in_rules_and_faq(self):
        for name in ("game_rules", "game_faq"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, "Qualifiche Sprint")
                self.assertNotIn("shootout", response.content.decode().lower())


@override_settings(STORAGES=TEST_STORAGES)
class GamePageRulesLinksTests(TestCase):
    """#231: la pagina del gioco porta al regolamento e alle domande frequenti,
    da anonimi e da utenti con l'accesso."""

    def test_links_for_everyone(self):
        user = get_user_model().objects.create_user(
            username="lettore", email="lettore@example.com", password="pw123456!"
        )
        for login in (False, True):
            if login:
                self.client.force_login(user)
            with self.subTest(login=login):
                response = self.client.get(reverse("game"))

                self.assertContains(response, f'href="{reverse("game_rules")}"')
                self.assertContains(response, f'href="{reverse("game_faq")}"')


@override_settings(STORAGES=TEST_STORAGES)
class RulesPenaltiesAndTiebreakersTests(TestCase):
    """#259: il regolamento pubblico descrive penalità e spareggi come da
    regolamento 2026, con sucate solo sul GP e i tagli dello shootout del 2026."""

    def test_sections_and_corrected_texts(self):
        response = self.client.get(reverse("game_rules"))

        for anchor in ("spareggi", "penalita"):
            self.assertContains(response, f'id="{anchor}"')
            self.assertContains(response, f'href="#{anchor}"')
        # Due processi diversi: GP (C.3, #154) e qualifica del sabato (D.1.a.2, #153).
        self.assertContains(response, "Gran Premio non scelto")
        self.assertContains(response, "«bruciato»")
        self.assertContains(response, "Le Sprint non contano")
        self.assertNotContains(response, "sprint incluse")
        self.assertContains(response, "fuori dai primi 16")
        self.assertNotContains(response, "oltre la 15")
        self.assertContains(response, "la parte che avanza si toglie dal costo")


@override_settings(STORAGES=TEST_STORAGES)
class SiteHeaderTests(TestCase):
    """Header e footer uguali ovunque, menu accessibili (#93). Nell'header solo il
    logo, il tema e accesso/iscrizione o il menu utente, anche su mobile (#131)."""

    def _parts(self, response):
        html = response.content.decode()
        header = html[html.index("<header") : html.index("</header>")]
        footer = html[html.index("<footer") : html.index("</footer>")]
        return header, footer

    def test_anonymous_visitor_gets_the_logo_and_the_login_links_only(self):
        header, footer = self._parts(self.client.get(reverse("game")))

        self.assertEqual(header.count(f'href="{reverse("home")}"'), 1)  # il logo
        self.assertIn(f'href="{reverse("login")}"', header)
        self.assertIn(f'href="{reverse("register")}"', header)
        for name in ("f1_drivers_standings", "game", "user_dashboard"):
            with self.subTest(route=name):
                self.assertNotIn(f'href="{reverse(name)}"', header)
        # Niente pannello mobile: non c'è più niente da metterci.
        self.assertNotIn("nav-toggle", header)
        self.assertNotIn('id="user-menu"', header)
        # Le pagine tolte dall'header restano raggiungibili dal footer.
        for name in ("home", "f1_drivers_standings", "game"):
            with self.subTest(footer=name):
                self.assertIn(f'href="{reverse(name)}"', footer)

    def test_logged_in_user_gets_the_user_menu_only(self):
        user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )
        self.client.force_login(user)

        header, _ = self._parts(self.client.get(reverse("user_dashboard")))

        self.assertIn('aria-controls="user-menu" aria-expanded="false"', header)
        self.assertIn(f'href="{reverse("account")}"', header)
        # La voce della sezione aperta è evidenziata anche nel menu utente.
        self.assertIn(
            f'<a href="{reverse("user_dashboard")}" class="nav-link" '
            'aria-current="page">',
            header,
        )
        self.assertIn(f'action="{reverse("logout")}"', header)
        self.assertEqual(header.count(f'href="{reverse("home")}"'), 1)  # il logo
        for name in ("login", "register", "f1_drivers_standings", "game"):
            with self.subTest(route=name):
                self.assertNotIn(f'href="{reverse(name)}"', header)
        self.assertNotIn("nav-toggle", header)

    def test_toasts_are_announced_and_errors_are_alerts(self):
        html = render_to_string(
            "fantaApp/base.html",
            {
                "messages": [
                    Message(messages.SUCCESS, "Scelta salvata"),
                    Message(messages.ERROR, "Credito insufficiente"),
                ]
            },
        )

        self.assertIn('role="status" aria-live="polite"', html)
        self.assertEqual(html.count('role="alert"'), 1)
        # #291: app.js keeps role="alert" toasts until closed, so every toast
        # needs its close button, at least 32×32 px (.toast-close).
        self.assertEqual(
            html.count('data-toast-close class="toast-close" aria-label="Chiudi l\'avviso"'),
            2,
        )


@override_settings(STORAGES=TEST_STORAGES)
class F1RaceResultsPageTests(WeekendPagesFixture, TestCase):
    """#134: risultati F1 di un weekend, pagina pubblica; dalla home ci si arriva
    dai weekend già corsi con i risultati importati."""

    def test_open_to_everyone_with_the_grand_prix(self):
        response = self.client.get(reverse("f1_race_results", args=[2026, 1]))

        self.assertContains(response, "Gran Premio")
        self.assertContains(response, "Smoke1")
        self.assertContains(response, "Pos.")
        # Weekend classico: niente sezione Sprint.
        labels = [race["label"] for race in response.context["races"]]
        self.assertEqual(labels, ["Gran Premio"])

    def test_sprint_weekend_shows_both_races(self):
        response = self.client.get(reverse("f1_race_results", args=[2026, 2]))

        self.assertEqual(
            [r["label"] for r in response.context["races"]], ["Gran Premio", "Sprint"]
        )
        # Il GP del weekend sprint non ha ancora risultati nel fixture.
        self.assertContains(response, "Risultati non ancora disponibili.")

    def test_unknown_round_is_not_found(self):
        response = self.client.get(reverse("f1_race_results", args=[2026, 99]))

        self.assertEqual(response.status_code, 404)

    def test_home_links_past_weekends_with_results(self):
        past = timezone.now() - timedelta(days=30)
        for weekend in (self.regular_weekend, self.sprint_weekend):
            for field in (
                "sprint_qualifying_start",
                "sprint_start",
                "qualifying_start",
                "race_start",
            ):
                if getattr(weekend, field):
                    setattr(weekend, field, past)
            weekend.save()

        response = self.client.get(reverse("home"))

        self.assertContains(
            response, f'href="{reverse("f1_race_results", args=[2026, 1])}"'
        )
        # Il GP del weekend sprint non ha risultati: niente link.
        self.assertNotContains(
            response, f'href="{reverse("f1_race_results", args=[2026, 2])}"'
        )


@override_settings(STORAGES=TEST_STORAGES)
class FooterRulesLinksTests(TestCase):
    """#232: il footer, presente in tutte le pagine, porta a regolamento e
    domande frequenti."""

    def test_footer_links_on_every_page(self):
        for name in ("home", "game", "login", "f1_drivers_standings"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("game_rules")}"')
                self.assertContains(response, f'href="{reverse("game_faq")}"')


@override_settings(STORAGES=TEST_STORAGES)
class PrivacyPageTests(TestCase):
    """#107: informativa privacy aperta a tutti, raggiungibile dal footer e
    richiamata sotto il pulsante di registrazione."""

    def test_open_to_everyone(self):
        from .views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("privacy"))

        self.assertContains(response, "Informativa sulla privacy")
        self.assertContains(response, "contitolari del trattamento")
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertContains(response, "17 novembre 2026")
        for anchor in ("titolari", "dati", "conservazione", "cookie", "diritti"):
            self.assertContains(response, f'id="{anchor}"')

    def test_profile_link_only_with_login(self):
        response = self.client.get(reverse("privacy"))
        self.assertNotContains(response, f'href="{reverse("account_profile")}"')

        user = get_user_model().objects.create_user(
            username="lettore", email="lettore@example.com", password="pw123456!"
        )
        self.client.force_login(user)
        response = self.client.get(reverse("privacy"))
        self.assertContains(response, f'href="{reverse("account_profile")}"')

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "game_rules"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("privacy")}"')

    def test_sign_up_notice(self):
        response = self.client.get(reverse("register"))

        self.assertContains(response, "almeno 18 anni")
        self.assertContains(response, f'href="{reverse("privacy")}"')


@override_settings(STORAGES=TEST_STORAGES)
class TermsPageTests(TestCase):
    """#109: termini d'uso aperti a tutti, raggiungibili dal footer e accettati
    con la registrazione."""

    def test_open_to_everyone(self):
        from .views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("terms"))

        self.assertContains(response, "Termini e condizioni d'uso")
        self.assertContains(response, "gratuito e senza scopo di lucro")
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertContains(response, f'href="{reverse("game_rules")}"')
        self.assertContains(response, f'href="{reverse("privacy")}"')
        self.assertContains(response, "17 novembre 2026")

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "privacy"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("terms")}"')

    def test_accepted_at_sign_up(self):
        response = self.client.get(reverse("register"))

        self.assertContains(response, "accetti i")
        self.assertContains(response, f'href="{reverse("terms")}"')


@override_settings(STORAGES=TEST_STORAGES)
class AboutPageTests(TestCase):
    """#108: Chi siamo aperta a tutti, con i soprannomi del team e i contatti
    senza telefoni."""

    def test_open_to_everyone(self):
        from .views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("about"))

        self.assertContains(response, "Chi siamo")
        for nickname in ("Fede", "Pile", "Vice", "TheGabro"):
            self.assertContains(response, nickname)
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertNotContains(response, "missionwinnow")

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "terms"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("about")}"')


@override_settings(STORAGES=TEST_STORAGES)
class DriversStandingsTests(TestCase):
    """#95: classifica piloti F1 dopo l'ultimo round importato, aperta a tutti."""

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Suzuka", country="Japan", location="Suzuka", api_id="suzuka"
        )
        self.round_1 = Weekend.objects.create(
            circuit=circuit,
            event_name="Australian Grand Prix",
            round_number=1,
            season=2026,
        )
        self.round_2 = Weekend.objects.create(
            circuit=circuit,
            event_name="Japanese Grand Prix",
            round_number=2,
            season=2026,
        )
        self.ferrari = Team.objects.create(
            name="Ferrari", short_name="FER", api_id="ferrari", nationality="Italian"
        )
        self.mclaren = Team.objects.create(
            name="McLaren", short_name="MCL", api_id="mclaren", nationality="British"
        )
        self.leclerc = Driver.objects.create(
            first_name="Charles",
            last_name="Leclerc",
            short_name="LEC",
            team=self.ferrari,
            season=2026,
            api_id="leclerc",
        )
        self.norris = Driver.objects.create(
            first_name="Lando",
            last_name="Norris",
            short_name="NOR",
            team=self.mclaren,
            season=2026,
            api_id="norris",
        )

    def test_shows_a_message_when_there_are_no_standings_yet(self):
        response = self.client.get(reverse("f1_drivers_standings"))

        self.assertContains(response, "La classifica non è ancora disponibile")

    def test_shows_the_latest_round_in_position_order(self):
        DriverStanding.objects.create(
            weekend=self.round_1, driver=self.leclerc, position=1, points=25, wins=1
        )
        DriverStanding.objects.create(
            weekend=self.round_2, driver=self.norris, position=1, points=43, wins=1
        )
        DriverStanding.objects.create(
            weekend=self.round_2, driver=self.leclerc, position=2, points=37, wins=1
        )

        response = self.client.get(reverse("f1_drivers_standings"))

        self.assertContains(response, "Dopo il round 2 · Japanese Grand Prix")
        self.assertEqual(
            [row["driver"] for row in response.context["rows"]],
            [self.norris, self.leclerc],
        )
        self.assertNotContains(response, ">25<")

    def test_team_is_the_one_of_that_weekend(self):
        # Pilota passato in McLaren: la riga segue il roster del weekend, non Driver.team.
        WeekendParticipant.objects.create(
            weekend=self.round_2, driver=self.leclerc, team=self.mclaren
        )
        DriverStanding.objects.create(
            weekend=self.round_2, driver=self.leclerc, position=1, points=25, wins=1
        )

        response = self.client.get(reverse("f1_drivers_standings"))

        self.assertEqual(response.context["rows"][0]["team"], self.mclaren)
        self.assertContains(response, 'class="team-mcl"')


@override_settings(STORAGES=TEST_STORAGES)
class SiteHomeTests(TestCase):
    """#92: home del sito per tutti, con il programma della stagione corrente."""

    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Monza", country="Italy", location="Monza", api_id="monza"
        )
        self.now = timezone.now()

    def _weekend(self, round_number, race_in_days, season=2026, **fields):
        return Weekend.objects.create(
            circuit=self.circuit,
            event_name=f"Round {round_number} Grand Prix",
            round_number=round_number,
            season=season,
            race_start=self.now + timedelta(days=race_in_days),
            **fields,
        )

    def test_logged_in_users_see_the_home_instead_of_a_redirect(self):
        user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "fantaApp/site/home.html")
        self.assertContains(response, f'href="{reverse("game")}"')

    def test_next_grand_prix_comes_first_and_past_weekends_are_apart(self):
        self._weekend(1, race_in_days=-7)
        upcoming = self._weekend(2, race_in_days=3)
        self._weekend(3, race_in_days=10)
        self._weekend(24, race_in_days=-400, season=2025)

        response = self.client.get(reverse("home"))

        self.assertEqual(response.context["season"], 2026)
        self.assertEqual(response.context["next_weekend"]["weekend"], upcoming)
        self.assertEqual(
            [i["weekend"].round_number for i in response.context["upcoming"]], [2, 3]
        )
        self.assertEqual(
            [i["weekend"].round_number for i in response.context["past"]], [1]
        )
        self.assertContains(response, "Prossimo Gran Premio")
        self.assertNotContains(response, "Round 24 Grand Prix")

    def test_sessions_are_listed_in_time_order_with_italian_names(self):
        race = self.now + timedelta(days=3)
        self._weekend(
            1,
            race_in_days=3,
            weekend_type="sprint",
            fp1_start=race - timedelta(days=2),
            sprint_qualifying_start=race - timedelta(days=2, hours=-4),
            sprint_start=race - timedelta(days=1, hours=4),
            qualifying_start=race - timedelta(days=1),
        )

        response = self.client.get(reverse("home"))

        self.assertEqual(
            [s["label"] for s in response.context["next_weekend"]["sessions"]],
            ["Libere 1", "Qualifiche Sprint", "Sprint", "Qualifiche", "Gran Premio"],
        )
        self.assertContains(response, "Weekend sprint")

    def test_season_over_and_empty_calendar_messages(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "Calendario non ancora disponibile")

        self._weekend(1, race_in_days=-7)
        response = self.client.get(reverse("home"))
        self.assertContains(response, "La stagione 2026 è conclusa")

    def test_number_of_queries_does_not_grow_with_the_weekends(self):
        self._weekend(1, race_in_days=3)
        with CaptureQueriesContext(connection) as few:
            self.client.get(reverse("home"))

        for round_number in range(2, 12):
            self._weekend(round_number, race_in_days=round_number * 7)
        with CaptureQueriesContext(connection) as many:
            self.client.get(reverse("home"))

        self.assertEqual(len(many), len(few))


@override_settings(STORAGES=TEST_STORAGES)
class AuthPagesTests(TestCase):
    """#94: iscrizione e accesso, testi e regole in italiano."""

    def _register(self, **overrides):
        data = {
            "username": "nuovo",
            "email": "nuovo@example.com",
            "password": "Pista-Monza-1922",
            "password2": "Pista-Monza-1922",
            **overrides,
        }
        return self.client.post(reverse("register"), data)

    def test_sign_up_page_shows_the_password_rules_in_italian(self):
        response = self.client.get(reverse("register"))

        self.assertContains(
            response, "La tua password deve contenere almeno 8 caratteri."
        )
        self.assertContains(response, 'aria-describedby="id_password_help"')

    def test_sign_up_logs_in_and_lands_on_my_championships(self):
        response = self._register()

        self.assertRedirects(response, reverse("user_dashboard"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_weak_passwords_are_rejected_in_italian(self):
        response = self._register(password="password123", password2="password123")

        self.assertContains(response, "Questa password è troppo comune.")
        self.assertFalse(get_user_model().objects.filter(username="nuovo").exists())

    def test_email_is_required(self):
        response = self._register(email="")

        self.assertContains(response, "Questo campo è obbligatorio.")
        self.assertFalse(get_user_model().objects.filter(username="nuovo").exists())

    def test_login_error_does_not_reveal_whether_the_user_exists(self):
        get_user_model().objects.create_user(
            username="esiste", email="esiste@example.com", password="Pista-Monza-1922"
        )

        unknown = self.client.post(
            reverse("login"), {"identifier": "nessuno", "password": "x"}
        )
        wrong = self.client.post(
            reverse("login"), {"identifier": "esiste", "password": "sbagliata"}
        )

        for response in (unknown, wrong):
            self.assertContains(response, "Username, email o password non corretti.")
@override_settings(STORAGES=TEST_STORAGES)
class AccountOverviewTests(TestCase):
    """#96: area account, panoramica raggiungibile dal menu utente."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )

    def test_requires_login(self):
        url = reverse("account")

        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

    def test_shows_the_account_data_and_the_championships_link(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("account"))

        self.assertContains(response, "pilota@example.com")
        self.assertContains(response, "Non giochi ancora in nessun campionato.")
        self.assertContains(response, f'href="{reverse("user_dashboard")}"')
        # La voce Account del menu utente e quella del menu laterale sono evidenziate.
        self.assertContains(
            response,
            f'<a href="{reverse("account")}" class="nav-link" aria-current="page">',
        )
@override_settings(STORAGES=TEST_STORAGES)
class AccountPersonalDataTests(TestCase):
    """#97: Account → Dati personali, username, nome e cognome."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )
        get_user_model().objects.create_user(
            username="occupato",
            email="occupato@example.com",
            password="Pista-Monza-1922",
        )
        self.client.force_login(self.user)

    def _save(self, **data):
        return self.client.post(
            reverse("account_profile"),
            {"username": "pilota", "first_name": "", "last_name": "", **data},
            follow=True,
        )

    def test_saves_the_data_with_a_confirmation(self):
        response = self._save(
            username="pilota-nuovo", first_name="Ada", last_name="Rossi"
        )

        self.user.refresh_from_db()
        self.assertEqual(
            (self.user.username, self.user.first_name, self.user.last_name),
            ("pilota-nuovo", "Ada", "Rossi"),
        )
        self.assertContains(response, "Dati personali salvati.")

    def test_username_already_taken_is_rejected_in_italian(self):
        response = self._save(username="occupato")

        self.assertContains(response, "Questo username è già in uso.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "pilota")

    def test_player_names_in_championships_do_not_change(self):
        championship = Championship.objects.create(name="Coppa", year=2026)
        league = League.objects.create(championship=championship, name="Lega")
        player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=championship,
            league=league,
            player_name="Pilota",
        )

        self._save(username="pilota-nuovo")

        player.refresh_from_db()
        self.assertEqual(player.player_name, "Pilota")

    def test_email_is_shown_but_not_editable(self):
        response = self.client.get(reverse("account_profile"))

        self.assertContains(response, "pilota@example.com")
        self.assertNotContains(response, 'name="email"')
@override_settings(STORAGES=TEST_STORAGES)
class AccountChangePasswordTests(TestCase):
    """#98: Account → Sicurezza, cambio password restando collegati."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )
        self.client.force_login(self.user)

    def _change(self, old, new1, new2=None):
        return self.client.post(
            reverse("account_security"),
            {"old_password": old, "new_password1": new1, "new_password2": new2 or new1},
            follow=True,
        )

    def test_success_keeps_the_user_logged_in(self):
        response = self._change("Pista-Monza-1922", "Curva-Parabolica-71")

        self.assertContains(response, "Password cambiata.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Curva-Parabolica-71"))
        # Ancora dentro: la pagina dell'account si apre senza passare dal login.
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)

    def test_wrong_current_password_is_an_error(self):
        response = self._change("sbagliata", "Curva-Parabolica-71")

        self.assertContains(response, "La password attuale non è corretta.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Pista-Monza-1922"))

    def test_rules_and_errors_are_in_italian(self):
        page = self.client.get(reverse("account_security"))
        self.assertContains(page, "La tua password deve contenere almeno 8 caratteri.")

        response = self._change("Pista-Monza-1922", "password123")
        self.assertContains(response, "Questa password è troppo comune.")


@override_settings(STORAGES=TEST_STORAGES)
class ChampionshipEntryTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#155: si entra in un campionato per giocare (o per gestirlo); le schede
    sono Gioca · Classifiche · Info · Gestione."""

    def _open(self, user):
        self.client.force_login(user)
        return self.client.get(
            reverse("championship_dashboard", args=[self.championship.id])
        )

    def _guest(self):
        return get_user_model().objects.create_user(
            username="ospite", email="ospite@example.com", password="password123"
        )

    def test_player_lands_on_the_next_weekend(self):
        response = self._open(self.user)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_section"], "next_weekend")
        self.assertContains(response, "GP Regular")

    def test_manager_who_does_not_play_lands_on_the_manage_tab(self):
        manager = self._guest()
        ChampionshipManager.objects.create(user=manager, championship=self.championship)

        response = self._open(manager)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_section"], "manage_players")

    def test_user_who_does_not_play_lands_on_the_general_standings(self):
        response = self._open(self._guest())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_section"], "standings_general")

    def test_tabs_are_play_then_standings_then_info_then_manage(self):
        html = self._open(self.user).content.decode()
        c = self.championship.id

        positions = [
            html.index(f'href="{reverse(name, args=[c])}"')
            for name in (
                "championship_next_weekend",
                "championship_league_standings",
                "championship_info",
                "championship_manage_players",
            )
        ]
        self.assertEqual(positions, sorted(positions))

    def test_standings_tab_opens_the_general_standings_for_users_who_do_not_play(self):
        html = self._open(self._guest()).content.decode()
        c = self.championship.id

        # La scheda viene prima delle sotto-schede: il primo link alle
        # classifiche è quello della scheda, e porta alla Generale.
        general = html.index(
            f'href="{reverse("championship_general_standings", args=[c])}"'
        )
        league = html.index(
            f'href="{reverse("championship_league_standings", args=[c])}"'
        )
        self.assertLess(general, league)

    def test_play_tab_counts_the_choices_left_for_the_next_weekend(self):
        # Primo weekend della fixture: qualifica e Gran Premio, nessuna scelta fatta.
        response = self._open(self.user)

        self.assertEqual(response.context["play_pending"], 2)
        self.assertContains(
            response, "2<span class=\"sr-only\"> scelte da fare nel prossimo weekend"
        )
        # #390: badge pieno, che si stacca dalla barra delle schede
        self.assertContains(response, '<span class="badge-count ml-1.5">2<')

    def test_no_counter_for_users_who_do_not_play(self):
        response = self._open(self._guest())

        self.assertEqual(response.context["play_pending"], 0)
        self.assertNotContains(response, "da fare nel prossimo weekend")

    def test_next_weekend_has_its_own_address(self):
        self.assertEqual(
            reverse("championship_next_weekend", args=[7]), "/championships/7/play/"
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        self.assertEqual(response.context["active_section"], "next_weekend")
        self.assertContains(response, "GP Regular")


@override_settings(STORAGES=TEST_STORAGES)
class LeaveChampionshipTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#160: un giocatore che non è manager lascia il campionato scrivendone il nome."""

    def setUp(self):
        super().setUp()
        self.leaver = ChampionshipPlayer.objects.create(
            user=self.outsider,
            championship=self.championship,
            league=self.league,
            player_name="Uscente",
        )
        PlayerRaceResult.objects.create(
            player=self.leaver,
            race=self.regular_race,
            credit_spent=50,
            fia_points=10,
            total_points=10,
        )
        self.url = reverse("championship_leave", args=[self.championship.id])

    def _leave(self, user, name):
        self.client.force_login(user)
        return self.client.post(self.url, {"championship_name": name}, follow=True)

    def test_tab_is_shown_only_to_players_who_are_not_managers(self):
        self.client.force_login(self.outsider)
        self.assertContains(self.client.get(self.url), f'href="{self.url}"')

        self.client.force_login(self.user)  # gioca ed è manager
        page = self.client.get(
            reverse("championship_info", args=[self.championship.id])
        )
        self.assertNotContains(page, f'href="{self.url}"')

    def test_right_name_removes_the_player_with_choices_and_results(self):
        response = self._leave(self.outsider, f"  {self.championship.name} ")

        self.assertRedirects(response, reverse("user_dashboard"))
        self.assertContains(response, "Disiscrizione da «Smoke Cup» completata.")
        self.assertFalse(ChampionshipPlayer.objects.filter(pk=self.leaver.pk).exists())
        self.assertFalse(
            PlayerRaceResult.objects.filter(player_id=self.leaver.pk).exists()
        )

        standings = self.client.get(
            reverse("championship_general_standings", args=[self.championship.id])
        )
        self.assertNotContains(standings, "Uscente")

    def test_wrong_name_leaves_everything_as_it_was(self):
        response = self._leave(self.outsider, "Smoke")

        self.assertContains(response, "la disiscrizione non è avvenuta")
        self.assertTrue(ChampionshipPlayer.objects.filter(pk=self.leaver.pk).exists())

    def test_manager_cannot_leave(self):
        response = self._leave(self.user, self.championship.name)

        self.assertContains(response, "I manager non possono disiscriversi")
        self.assertTrue(
            ChampionshipPlayer.objects.filter(
                user=self.user, championship=self.championship
            ).exists()
        )

    def test_user_not_enrolled_gets_a_clear_error(self):
        guest = get_user_model().objects.create_user(
            username="ospite", email="ospite@example.com", password="password123"
        )

        response = self._leave(guest, self.championship.name)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Non sei iscritto a «Smoke Cup».")


@override_settings(STORAGES=TEST_STORAGES)
class CancelledWeekendPagesTests(WeekendPagesFixture, TestCase):
    """#161: a cancelled Grand Prix disappears from the championship pages."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.sprint_weekend.deleted_at = timezone.now()
        self.sprint_weekend.save(update_fields=["deleted_at"])

    def test_season_pages_do_not_list_it(self):
        for name in ("championship_calendar", "championship_next_weekend"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.championship.id]))

                self.assertContains(response, "GP Regular")
                self.assertNotContains(response, "GP Sprint")

    def test_my_choices_does_not_count_it_as_skipped(self):
        past = timezone.now() - timedelta(days=30)
        Weekend.objects.update(
            sprint_qualifying_start=past, sprint_start=past, qualifying_start=past, race_start=past
        )

        response = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        self.assertEqual(response.context["skipped_weekends"], [self.regular_weekend])

    def test_weekend_page_is_not_found(self):
        response = self.client.get(
            reverse("weekend_details", args=[self.championship.id, self.sprint_weekend.id])
        )

        self.assertEqual(response.status_code, 404)


@override_settings(STORAGES=TEST_STORAGES)
class WeekendBreadcrumbTests(WeekendPagesFixture, TestCase):
    """#63: percorso campionato › partenza › weekend › sessione sulle pagine del
    weekend; #156: il secondo livello è la pagina da cui si è partiti."""

    WEEKEND_PAGES = (
        "weekend_details",
        "sprint_race_qualifying_choice",
        "race_qualifying_choice",
        "race_qualifying_multi_choice",
        "sprint_race_choice",
        "regular_race_choice",
        "sprint_race_results",
        "regular_race_results",
        "race_qualifying_results",
    )

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        self.choice_url = reverse(
            "regular_race_choice",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.championship_url = reverse("championship_dashboard", args=[c])
        self.play_url = reverse("championship_next_weekend", args=[c])
        self.calendar_url = reverse("championship_calendar", args=[c])
        self.weekend_url = reverse("weekend_details", args=[c, self.regular_weekend.id])

    def _crumbs(self, page):
        return [(crumb["label"], crumb["url"]) for crumb in page.context["breadcrumb"]]

    def test_every_weekend_page_has_the_breadcrumb_and_no_back_link(self):
        pages = self.pages()
        for name in self.WEEKEND_PAGES:
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=pages[name]))

                self.assertContains(response, '<nav aria-label="Percorso"', count=1)
                self.assertContains(response, '<span aria-current="page"', count=1)
                self.assertNotContains(response, "← Eventi del weekend")

    def test_next_weekend_links_to_choices_and_weekend_with_from_play(self):
        response = self.client.get(self.play_url)

        self.assertContains(response, f'href="{self.choice_url}?from=play"')
        self.assertContains(response, f'href="{self.weekend_url}?from=play"')

    def test_from_play_goes_straight_back_to_the_next_weekend_even_after_saving(self):
        page = self.client.get(f"{self.choice_url}?from=play")
        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Prossimo weekend", self.play_url),
                ("Gran Premio", None),
            ],
        )

        drivers = [grid.driver_id for grid in self.regular_race.starting_grid.all()]
        response = self.client.post(
            f"{self.choice_url}?from=play",
            {"drivers": drivers, "pupillo_driver_id": drivers[0]},
        )

        self.assertRedirects(
            response, f"{self.choice_url}?from=play", fetch_redirect_response=False
        )
        self.assertEqual(self.regular_race.playerracechoice_set.count(), 2)

    def test_otherwise_goes_through_the_calendar(self):
        page = self.client.get(self.choice_url)

        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Calendario gare", self.calendar_url),
                ("R1 GP Regular", self.weekend_url),
                ("Gran Premio", None),
            ],
        )

    def test_unknown_from_is_ignored(self):
        page = self.client.get(f"{self.choice_url}?from=https://example.com")

        self.assertEqual(self._crumbs(page)[1], ("Calendario gare", self.calendar_url))
        self.assertNotContains(page, "example.com")

    def test_weekend_page_keeps_the_origin_in_its_links(self):
        # Qualifiche iniziate: «Risultati» sulla loro riga (#284), «Scegli» sul GP.
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        page = self.client.get(f"{self.weekend_url}?from=play")

        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Prossimo weekend", self.play_url),
                ("R1 GP Regular", None),
            ],
        )
        self.assertContains(page, f'href="{self.choice_url}?from=play"')
        results_url = reverse(
            "race_qualifying_results",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )
        self.assertContains(page, f'href="{results_url}?from=play"')


class SucateMagateTests(WeekendPagesFixture, TestCase):
    """#167: sucata = 5 punti o meno, magata = 43 punti o più (regolamento C.2, E.2).
    #258: tutte e due solo sul Gran Premio, mai sulla Sprint."""

    def _result(self, player, race, total_points):
        PlayerRaceResult.objects.create(
            player=player,
            race=race,
            credit_spent=0,
            fia_points=0,
            total_points=total_points,
        )

    def _stats(self):
        players = ChampionshipPlayer.objects.filter(
            championship=self.championship
        ).order_by("player_name")
        rows, _, _ = dashboard._season_standings_rows(self.championship, players)
        return {
            row["player"].player_name: (
                row["values"]["magate"],
                row["values"]["sucate"],
            )
            for row in rows
        }

    def test_thresholds_are_included(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        other = ChampionshipPlayer.objects.create(
            user=self.outsider,
            championship=self.championship,
            league=self.league,
            player_name="Altro",
        )
        sprint_weekend_race = Race.objects.get(
            weekend=self.sprint_weekend, type="regular"
        )

        self._result(player, self.regular_race, 43)  # magata
        self._result(player, sprint_weekend_race, 5)  # sucata
        self._result(other, self.regular_race, 42.9)
        self._result(other, self.sprint_race, 5)  # Sprint: non conta
        self._result(other, sprint_weekend_race, 5.1)

        self.assertEqual(self._stats(), {"Giocatore": ("1", "1"), "Altro": ("0", "0")})

    def test_a_weekend_with_points_only_from_the_sprint_is_a_sucata(self):
        # Esempio di Davide (10/11): 8 punti dalla Sprint e 2 dal GP → sucata.
        player = ChampionshipPlayer.objects.get(user=self.user)
        sprint_weekend_race = Race.objects.get(
            weekend=self.sprint_weekend, type="regular"
        )
        self._result(player, self.sprint_race, 8)
        self._result(player, sprint_weekend_race, 2)

        self.assertEqual(self._stats(), {"Giocatore": ("0", "1")})


@override_settings(STORAGES=TEST_STORAGES)
class WeekendTeamColourTests(WeekendPagesFixture, TestCase):
    """#82: colore ed etichetta del pilota vengono dalla scuderia del weekend
    (WeekendParticipant), non da quella di inizio stagione (Driver.team)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        # Nel weekend regular il pilota 2 corre per un'altra scuderia (come Lawson
        # in Red Bull in Olanda); nel weekend sprint torna nella sua.
        self.loan_team = Team.objects.create(
            name="Alfa Prestito",
            short_name="PRS",
            api_id="team-loan",
            nationality="IT",
        )
        self.moved = Driver.objects.get(api_id="drv-smoke-2")
        self.season_team = self.moved.team
        WeekendParticipant.objects.filter(
            weekend=self.regular_weekend, driver=self.moved
        ).update(team=self.loan_team)

    def _get(self, name, weekend, event):
        return self.client.get(
            reverse(name, args=[self.championship.id, weekend.id, event.id])
        )

    def test_race_results_use_the_team_of_that_weekend(self):
        regular = self._get(
            "regular_race_results", self.regular_weekend, self.regular_race
        )
        sprint = self._get("sprint_race_results", self.sprint_weekend, self.sprint_race)

        self.assertContains(regular, 'class="team-prs"')
        self.assertNotContains(sprint, "team-prs")

    def test_race_choice_uses_the_team_of_that_weekend(self):
        response = self._get(
            "regular_race_choice", self.regular_weekend, self.regular_race
        )

        self.assertContains(response, 'data-driver-team-slug="prs"')

    def test_qualifying_picker_groups_the_driver_under_the_weekend_team(self):
        response = self._get(
            "race_qualifying_choice", self.regular_weekend, self.regular_qualifying
        )

        html = response.content.decode()
        loan_group = html.split('team-group team-prs">', 1)[1].split("</section>")[0]
        self.assertIn("Smoke2", loan_group)
        self.assertNotIn("Smoke1", loan_group)

    def test_my_choices_use_the_team_of_each_weekend(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        for race in (self.regular_race, self.sprint_race):
            PlayerRaceChoice.objects.create(
                player=player, race=race, driver=self.moved, spent_amount=10
            )

        response = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        self.assertContains(response, "team-chip team-prs", count=1)
        self.assertContains(response, "team-chip team-smk", count=1)

    def test_the_season_team_is_not_changed(self):
        self._get("regular_race_results", self.regular_weekend, self.regular_race)
        self._get(
            "race_qualifying_choice", self.regular_weekend, self.regular_qualifying
        )

        self.moved.refresh_from_db()
        self.assertEqual(self.moved.team, self.season_team)


@override_settings(STORAGES=TEST_STORAGES)
class GrandPrixResultsStateTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#191: i risultati del GP si aprono dal via, con la propria scelta e lo
    stato della gara finché i risultati non sono importati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_results",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )
        player = ChampionshipPlayer.objects.get(user=self.user)
        PlayerRaceChoice.objects.create(
            player=player,
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=120,
            is_pupillo=True,
        )

    def _race_started(self, ago, *, with_results=False):
        self.regular_weekend.race_start = timezone.now() - ago
        self.regular_weekend.save()
        if not with_results:
            self.regular_race.entries.all().delete()

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.regular_race.entries.all().delete()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response,
            reverse(
                "weekend_details",
                args=[self.championship.id, self.regular_weekend.id],
            )
            + "?from=play",
            fetch_redirect_response=False,
        )

    def test_during_the_race_shows_the_choice_and_race_in_progress(self):
        self._race_started(timedelta(hours=2, minutes=59))

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, "La tua gara")
        self.assertContains(response, "Smoke1")
        self.assertContains(response, "★ Pupillo")
        self.assertNotContains(response, "Punti guadagnati")

    def test_after_three_hours_without_results_says_not_published(self):
        self._race_started(timedelta(hours=3, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")
        self.assertNotContains(response, "Gara in corso")
        self.assertContains(response, "Smoke1")

    def test_with_results_shows_the_classification(self):
        self._race_started(timedelta(hours=1), with_results=True)

        response = self.client.get(self.url)

        self.assertEqual(response.context["session_state"], "results")
        self.assertNotContains(response, "Gara in corso")
        self.assertContains(response, "Punti guadagnati")

    def test_non_players_see_only_the_race_state(self):
        self._race_started(timedelta(hours=1))
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertNotContains(response, "La tua gara")


@override_settings(STORAGES=TEST_STORAGES)
class GrandPrixChoiceAccessTests(WeekendPagesFixture, TestCase):
    """Scelta del GP: dopo il via porta ai risultati (#184), senza griglia
    rimanda al weekend (#189), ha il pulsante dei risultati della qualifica (#198)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id
        self.url = reverse("regular_race_choice", args=[c, w, self.regular_race.id])
        self.results_url = reverse(
            "regular_race_results", args=[c, w, self.regular_race.id]
        )
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.qualifying_results_url = reverse(
            "race_qualifying_results", args=[c, w, self.regular_qualifying.id]
        )

    def _start_race(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(minutes=5)
        self.regular_weekend.save()

    def test_after_the_start_goes_to_the_results(self):
        self._start_race()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start_race()
        drivers = [grid.driver_id for grid in self.regular_race.starting_grid.all()]

        response = self.client.post(
            self.url, {"drivers": drivers, "pupillo_driver_id": drivers[0]}
        )

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(self.regular_race.playerracechoice_set.exists())

    def test_without_the_grid_goes_back_to_the_weekend(self):
        self.regular_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(response, self.weekend_url, fetch_redirect_response=False)
        self.assertIn(
            "non è ancora disponibile",
            str(list(messages.get_messages(response.wsgi_request))[0]),
        )

    def test_links_to_the_qualifying_results(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')

    def test_qualifying_results_button_is_greyed_out_without_results(self):
        self.regular_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.qualifying_results_url}"')
        self.assertContains(response, 'aria-disabled="true"')


@override_settings(STORAGES=TEST_STORAGES)
class SprintChoiceAccessTests(WeekendPagesFixture, TestCase):
    """Scelta della Sprint: dopo il via porta ai risultati (#185), senza griglia
    rimanda al weekend (#190), ha il pulsante dei risultati delle Qualifiche
    Sprint (#199)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.sprint_weekend.id
        self.url = reverse("sprint_race_choice", args=[c, w, self.sprint_race.id])
        self.results_url = reverse(
            "sprint_race_results", args=[c, w, self.sprint_race.id]
        )
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.sprint_qualifying_results_url = reverse(
            "sprint_race_qualifying_results", args=[c, w, self.sprint_qualifying.id]
        )

    def test_links_to_the_sprint_qualifying_results(self):
        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(
            response, f'href="{self.sprint_qualifying_results_url}?from=play"'
        )
        self.assertContains(response, "Risultati Qualifiche Sprint")

    def test_sprint_qualifying_results_button_is_greyed_out_without_results(self):
        self.sprint_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_qualifying_results_url}')
        self.assertContains(response, 'aria-disabled="true"')
        self.assertContains(response, "Risultati Qualifiche Sprint")

    def _start_sprint(self):
        self.sprint_weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.sprint_weekend.save()

    def test_opens_while_you_can_choose(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_after_the_start_goes_to_the_results(self):
        self._start_sprint()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start_sprint()
        driver = self.sprint_race.starting_grid.first().driver_id

        response = self.client.post(self.url, {"drivers": [driver]})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(self.sprint_race.playerracechoice_set.exists())

    def test_without_the_grid_goes_back_to_the_weekend(self):
        self.sprint_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(response, self.weekend_url, fetch_redirect_response=False)

    def test_page_asks_to_confirm_the_last_outbrake(self):
        """#341: race-choice.js gets the real balance and turns the dialog on."""
        player = ChampionshipPlayer.objects.get(user=self.user, championship=self.championship)
        player.available_credit = 12
        player.save(update_fields=["available_credit"])

        response = self.client.get(self.url)

        self.assertContains(response, 'data-balance="12"')
        # The summary shows the real balance, not the margin of the last outbrake
        self.assertContains(response, '<dd class="font-bold">12 FM</dd>')
        self.assertContains(response, 'data-last-outbrake-available="true"')
        self.assertContains(response, 'data-confirm-skip="true"')
        self.assertContains(response, 'id="confirm-dialog"')

    def test_no_confirmation_once_the_last_outbrake_is_used(self):
        player = ChampionshipPlayer.objects.get(user=self.user, championship=self.championship)
        player.last_outbrake_race = self.regular_race
        player.save(update_fields=["last_outbrake_race"])

        response = self.client.get(self.url)

        self.assertContains(response, 'data-last-outbrake-available="false"')


@override_settings(STORAGES=TEST_STORAGES)
class GrandPrixStartingGridTests(WeekendPagesFixture, TestCase):
    """#182: i piloti del GP si scelgono da una griglia di partenza, non da una tabella."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_choice",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )

    def test_drivers_follow_the_starting_grid_with_their_costs(self):
        response = self.client.get(self.url)

        html = response.content.decode()
        self.assertNotIn("<table", html)
        self.assertIn('class="start-grid"', html)
        self.assertLess(html.index("Smoke1"), html.index("Smoke2"))
        for option in response.context["driver_options"]:
            with self.subTest(position=option["grid_position"]):
                self.assertIn(f"P{option['grid_position']}</span>", html)
                self.assertIn(f"Griglia <strong>{option['grid_cost']}</strong>", html)
                self.assertIn(
                    f"Classifica <strong>{option['standings_cost']}</strong>", html
                )

    def test_every_slot_is_a_button_with_its_pupillo_star(self):
        response = self.client.get(self.url)

        self.assertContains(
            response, 'data-select-driver aria-pressed="false"', count=2
        )
        self.assertContains(response, "data-set-pupillo=", count=2)

    def test_drivers_beyond_the_budget_are_switched_off(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        player.available_credit = 0
        player.save()

        response = self.client.get(self.url)

        expensive = [o for o in response.context["driver_options"] if o["cost"] > 0]
        self.assertTrue(expensive)
        self.assertTrue(all(o["over_budget"] for o in expensive))
        self.assertContains(response, 'data-over-budget="true"')
        self.assertContains(response, "fuori budget")


@override_settings(STORAGES=TEST_STORAGES)
class SprintStartingGridTests(WeekendPagesFixture, TestCase):
    """#183: il pilota della Sprint si sceglie dalla griglia di partenza, con il
    solo costo e senza pupillo."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_choice",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )

    def test_drivers_follow_the_starting_grid_with_one_cost(self):
        response = self.client.get(self.url)

        html = response.content.decode()
        self.assertNotIn("<table", html)
        self.assertIn('class="start-grid"', html)
        self.assertLess(html.index("Smoke1"), html.index("Smoke2"))
        self.assertNotIn("Classifica <strong>", html)
        self.assertIn("Scuderia Smoke", html)
        self.assertContains(
            response, 'data-select-driver aria-pressed="false"', count=2
        )
        self.assertNotContains(response, "data-set-pupillo=")

    def test_the_sprint_qualifying_discount_reaches_the_summary(self):
        response = self.client.get(self.url)

        discount = response.context["sprint_qualifying_bonus"]["credit_discount"]
        self.assertContains(
            response, f'data-qualifying-bonus-credit-discount="{discount}"'
        )

    def test_drivers_beyond_the_budget_are_switched_off(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        player.available_credit = 0
        player.save()

        response = self.client.get(self.url)

        expensive = [o for o in response.context["driver_options"] if o["cost"] > 0]
        self.assertTrue(expensive)
        self.assertTrue(all(o["over_budget"] for o in expensive))
        self.assertContains(response, "fuori budget")


@override_settings(STORAGES=TEST_STORAGES)
class RaceChoiceSummaryTests(WeekendPagesFixture, TestCase):
    """#355: il riquadro delle scelte di GP e Sprint va dai fantamilioni
    disponibili ai rimanenti, senza il badge accanto al titolo. #359: la riga
    dello sconto pupillo parte nascosta, la mostra race-choice.js."""

    GP_ROWS = [
        "Fantamilioni disponibili",
        "Costo dei 2 piloti",
        "Sconto qualifica",
        "Sconto pupillo",
        "Totale speso",
        "Rimanenti dopo la scelta",
    ]
    SPRINT_ROWS = [
        "Fantamilioni disponibili",
        "Costo del pilota",
        "Sconto Qualifiche Sprint",
        "Totale speso",
        "Rimanenti dopo la scelta",
    ]

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.player.available_credit = 80
        self.player.save(update_fields=["available_credit"])
        self.gp_url = reverse(
            "regular_race_choice",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.sprint_url = reverse(
            "sprint_race_choice", args=[c, self.sprint_weekend.id, self.sprint_race.id]
        )

    def _summary(self, url):
        html = self.client.get(url).content.decode()
        return html[html.index('id="selected-drivers-list"') :]

    def test_rows_follow_the_agreed_order(self):
        for url, rows in (
            (self.gp_url, self.GP_ROWS),
            (self.sprint_url, self.SPRINT_ROWS),
        ):
            with self.subTest(url=url):
                summary = self._summary(url)
                positions = [summary.index(row) for row in rows]
                self.assertEqual(positions, sorted(positions))
                self.assertIn('<dd class="font-bold">80 FM</dd>', summary)
                self.assertIn(
                    '<span id="selected-remaining-credit">80</span> FM', summary
                )
                self.assertIn("I fantamilioni si scalano alla partenza.", summary)

    def test_the_balance_badge_left_the_title(self):
        for url in (self.gp_url, self.sprint_url):
            with self.subTest(url=url):
                self.assertNotContains(
                    self.client.get(url), "Fantamilioni disponibili:"
                )

    def test_reserved_credit_is_explained_under_the_balance(self):
        other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        PlayerRaceChoice.objects.create(
            player=self.player,
            race=other_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=15,
        )

        summary = self._summary(self.gp_url)

        self.assertIn('<dd class="font-bold">65 FM</dd>', summary)
        self.assertIn("Già tolti i 15 FM prenotati su gare future.", summary)

    def test_the_pupillo_discount_row_starts_hidden(self):
        self.assertContains(
            self.client.get(self.gp_url),
            '<div id="selected-pupillo-discount-row" class="flex justify-between" hidden>',
        )


@override_settings(STORAGES=TEST_STORAGES)
class LastOutbrakePagesTests(WeekendPagesFixture, TestCase):
    """#342: le pagine leggono dal servizio (#341) chi può ancora scegliere le
    gare. Tre casi: sopra zero, ultima staccata, a zero o sotto dopo l'ultima
    staccata (o sotto −30). Le qualifiche restano sempre aperte."""

    LOCKED_AFTER_OUTBRAKE = "ultima staccata già usata e fantamilioni a zero o sotto"
    LOCKED_BELOW_LIMIT = f"sotto −{-rules.MIN_CREDIT} fantamilioni"
    AVAILABLE = 'tracking-tight text-accent">Ultima staccata</span>: disponibile'
    USED = 'tracking-tight text-accent">ultima staccata</span> usata'

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.next_weekend_url = reverse("championship_next_weekend", args=[c])
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.gp_url = reverse("regular_race_choice", args=[c, w, self.regular_race.id])
        self.sprint_url = reverse(
            "sprint_race_choice", args=[c, self.sprint_weekend.id, self.sprint_race.id]
        )
        self.qualifying_url = reverse(
            "race_qualifying_choice", args=[c, w, self.regular_qualifying.id]
        )
        # Una gara diversa da quelle delle pagine provate: lì l'ultima staccata
        # è «già usata»
        self.other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")

    def _set_credit(self, credit, last_outbrake_race=None):
        self.player.available_credit = credit
        self.player.last_outbrake_race = last_outbrake_race
        self.player.save(update_fields=["available_credit", "last_outbrake_race"])

    def _choose_gp(self, spent_amount):
        for driver in Driver.objects.filter(api_id__startswith="drv-smoke-"):
            PlayerRaceChoice.objects.create(
                player=self.player,
                race=self.regular_race,
                driver=driver,
                spent_amount=spent_amount,
            )

    def _assert_can_choose(self):
        response = self.client.get(self.next_weekend_url)
        self.assertContains(response, f'href="{self.gp_url}?from=play"')
        self.assertNotContains(response, "Non puoi più scegliere le gare")
        # Qualifiche e Gran Premio, tutte e due da fare
        self.assertEqual(response.context["play_pending"], 2)
        self.assertContains(self.client.get(self.gp_url), 'data-locked="false"')

    def _assert_locked(self, reason):
        response = self.client.get(self.next_weekend_url)
        self.assertNotContains(response, f'href="{self.gp_url}?from=play"')
        self.assertContains(
            response,
            f"Non puoi più scegliere le gare: {reason}. Le qualifiche puoi ancora sceglierle.",
        )
        self.assertContains(
            response,
            f'aria-disabled="true" title="Non puoi più scegliere le gare: {reason}"',
        )
        # Le qualifiche restano aperte e sono l'unica scelta da fare
        self.assertContains(response, f'href="{self.qualifying_url}?from=play"')
        self.assertEqual(response.context["play_pending"], 1)

        weekend = self.client.get(self.weekend_url)
        self.assertNotContains(weekend, f'href="{self.gp_url}"')
        self.assertContains(weekend, f"Non puoi più scegliere le gare: {reason}.")
        self.assertContains(weekend, f'href="{self.qualifying_url}"')

        for url in (self.gp_url, self.sprint_url):
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'data-locked="true"')
                self.assertContains(
                    page, f"<strong>Non puoi più scegliere le gare:</strong> {reason}."
                )
                self.assertContains(
                    page,
                    f'disabled title="Non puoi più scegliere le gare: {reason}"',
                    count=2,
                )
                # Il motivo è nell'avviso: niente «fuori budget» sulle caselle
                self.assertNotContains(page, "fuori budget")

    # ── Sopra zero ───────────────────────────────────────────────────────
    def test_above_zero_choices_are_open_and_the_last_outbrake_is_available(self):
        self._assert_can_choose()
        self.assertContains(self.client.get(self.next_weekend_url), self.AVAILABLE)
        self.assertContains(
            self.client.get(
                reverse("championship_my_choices", args=[self.championship.id])
            ),
            self.AVAILABLE,
        )

    # ── Ultima staccata ──────────────────────────────────────────────────
    def test_negative_for_a_penalty_can_still_use_the_last_outbrake(self):
        self._set_credit(-10)

        self._assert_can_choose()

    def test_the_last_outbrake_race_can_still_be_changed(self):
        # Scelta del GP che porta a −20: è questa gara a usare l'ultima staccata
        self._set_credit(20, last_outbrake_race=self.regular_race)
        self._choose_gp(20)

        response = self.client.get(self.next_weekend_url)

        self.assertContains(response, f'href="{self.gp_url}?from=play"')
        self.assertNotContains(response, "Non puoi più scegliere le gare")
        self.assertContains(response, self.USED)
        self.assertContains(self.client.get(self.gp_url), 'data-locked="false"')

    def test_used_last_outbrake_badge_in_the_standings(self):
        self._set_credit(-20, last_outbrake_race=self.other_race)
        c = self.championship.id

        for name in (
            "championship_general_standings",
            "championship_league_standings",
            "championship_sprint_standings",
        ):
            with self.subTest(name=name):
                response = self.client.get(reverse(name, args=[c]))
                self.assertContains(response, self.USED)
                # Sotto 640 px sotto il nome, da 640 in su accanto
                self.assertContains(
                    response, '<span class="mt-1 block sm:mt-0 sm:ml-2 sm:inline">'
                )
        # Nelle qualifiche si sceglie ancora: lì il badge non c'è
        self.assertNotContains(
            self.client.get(reverse("championship_qualifying_standings", args=[c])),
            self.USED,
        )

    def test_no_badge_while_the_last_outbrake_is_available(self):
        response = self.client.get(
            reverse("championship_general_standings", args=[self.championship.id])
        )

        self.assertNotContains(response, self.USED)

    # ── A zero o sotto ───────────────────────────────────────────────────
    def test_at_zero_after_the_last_outbrake_races_are_locked(self):
        self._set_credit(0, last_outbrake_race=self.other_race)

        self._assert_locked(self.LOCKED_AFTER_OUTBRAKE)
        self.assertContains(self.client.get(self.next_weekend_url), self.USED)

    def test_below_the_limit_races_are_locked(self):
        self._set_credit(rules.MIN_CREDIT - 1)

        self._assert_locked(self.LOCKED_BELOW_LIMIT)
        self.assertContains(self.client.get(self.next_weekend_url), self.AVAILABLE)

    def test_a_locked_race_already_chosen_shows_modifica_switched_off(self):
        # Ultima staccata usata altrove e zero senza il GP: la scelta del GP
        # resta, ma non si cambia più
        self._set_credit(0, last_outbrake_race=self.other_race)
        self._choose_gp(5)

        response = self.client.get(self.next_weekend_url)

        self.assertContains(
            response,
            f'aria-disabled="true" title="Non puoi più scegliere le gare: '
            f'{self.LOCKED_AFTER_OUTBRAKE}">Modifica</span>',
        )
        self.assertContains(response, "✓ Scelta effettuata")

    def test_queries_do_not_grow_with_the_weekends_when_locked(self):
        self._set_credit(0, last_outbrake_race=self.other_race)
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.next_weekend_url)
        for round_number in range(3, 8):
            weekend = Weekend.objects.create(
                circuit=self.regular_weekend.circuit,
                event_name=f"GP {round_number}",
                round_number=round_number,
                season=2026,
                weekend_type="regular",
                race_start=timezone.now() + timedelta(days=7 * round_number),
            )
            Race.objects.create(weekend=weekend, type="regular")
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.next_weekend_url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class NextWeekendClickableNamesTests(WeekendPagesFixture, TestCase):
    """#102: in Prossimo weekend i weekend si aprono cliccando il nome, senza
    i pulsanti «Dettaglio weekend →» e «Apri →»."""

    def test_weekend_names_open_the_weekend(self):
        self.client.force_login(self.user)
        c = self.championship.id

        response = self.client.get(reverse("championship_next_weekend", args=[c]))

        for weekend in (self.regular_weekend, self.sprint_weekend):
            url = reverse("weekend_details", args=[c, weekend.id])
            self.assertContains(response, f'href="{url}?from=play"')
        self.assertNotContains(response, "Dettaglio weekend")
        self.assertNotContains(response, "Apri →")


@override_settings(STORAGES=TEST_STORAGES)
class SaturdayQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#186: dopo il via la scelta della qualifica del sabato porta ai risultati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = (
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        )
        self.url = reverse("race_qualifying_choice", args=[c, w, q])
        self.results_url = reverse("race_qualifying_results", args=[c, w, q])

    def _start(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(minutes=5)
        self.regular_weekend.save()

    def test_opens_before_the_start(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"driver": driver.id})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerQualifyingChoice.objects.exists())


@override_settings(STORAGES=TEST_STORAGES)
class SaturdayQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#379: nella scelta della qualifica del sabato, accanto alla griglia, i premi
    di ogni posizione presi dal regolamento, le scelte già usate per scuderia e
    cosa succede se non si sceglie."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_choice",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )

    def test_rewards_table_follows_the_rulebook(self):
        response = self.client.get(self.url)

        self.assertContains(response, "<details data-open-wide>")
        self.assertContains(response, "Quanto vale ogni posizione")
        for rule in weekend_views.rulebook()["regular_qualifying"]:
            with self.subTest(position=rule["position"]):
                self.assertContains(
                    response, f'<td class="font-semibold">P{rule["position"]}</td>'
                )
        best_discount = -min(
            rule["credit_change"]
            for rule in rules.REGULAR_QUALIFYING_BONUS_BY_POSITION.values()
        )
        self.assertContains(response, f"−{best_discount}</td>")
        self.assertNotContains(response, "pronostica il pilota")

    def test_rewards_table_is_on_the_right_and_scrolls_on_short_screens(self):
        html = self.client.get(self.url).content.decode()

        # Same structure as the Grand Prix choice: grid first, table after it
        self.assertLess(
            html.index('<div class="lg:col-span-2">'),
            html.index('<aside class="card lg:sticky lg:top-20">'),
        )
        self.assertIn("lg:max-h-[calc(100dvh-10rem)] lg:overflow-y-auto", html)
        self.assertIn('<thead class="sticky top-0">', html)

    def test_missed_choice_is_explained(self):
        response = self.client.get(self.url)

        book = weekend_views.rulebook()
        last = book["qualifying_last"]
        self.assertContains(response, f"malus di {last['credit_change']} fantamilioni")
        self.assertContains(response, f"dalla {book['qualifying_burn_from']}ª volta")

    def test_team_picks_count_this_weekend_too(self):
        limit = rules.REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM
        self.assertContains(self.client.get(self.url), f"0 di {limit} usate")

        PlayerQualifyingChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.regular_qualifying,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
        )

        self.assertContains(self.client.get(self.url), f"1 di {limit} usate")


@override_settings(STORAGES=TEST_STORAGES)
class SprintWeekendQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#187: dopo il via la qualifica a slot dei weekend sprint porta ai risultati;
    #200: pulsanti «Risultati Qualifiche Sprint» e «Risultati Sprint», le due
    sessioni sono già corse."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = (
            self.championship.id,
            self.sprint_weekend.id,
            self.sprint_weekend_qualifying.id,
        )
        self.url = reverse("race_qualifying_multi_choice", args=[c, w, q])
        self.results_url = reverse("race_qualifying_results", args=[c, w, q])
        self.sprint_results_url = reverse(
            "sprint_race_results", args=[c, w, self.sprint_race.id]
        )
        self.sprint_qualifying_results_url = reverse(
            "sprint_race_qualifying_results", args=[c, w, self.sprint_qualifying.id]
        )

    def _start(self):
        self.sprint_weekend.qualifying_start = timezone.now() - timedelta(minutes=5)
        self.sprint_weekend.save()

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"drivers_q1_pass": [driver.id]})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())

    def test_links_to_the_sprint_results(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.sprint_results_url}"')

    def test_sprint_results_button_is_greyed_out_without_results(self):
        self.sprint_race.entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_results_url}"')
        self.assertContains(response, 'aria-disabled="true"')

    def test_links_to_the_sprint_qualifying_results(self):
        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(
            response, f'href="{self.sprint_qualifying_results_url}?from=play"'
        )
        # Le Qualifiche Sprint (venerdì) vengono prima della Sprint (sabato).
        html = response.content.decode()
        self.assertLess(
            html.index("Risultati Qualifiche Sprint"),
            html.index("Risultati Sprint ↗"),
        )

    def test_sprint_qualifying_results_button_is_greyed_out_without_results(self):
        self.sprint_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_qualifying_results_url}')
        self.assertContains(response, 'aria-disabled="true"', count=1)
        # La Sprint ha i risultati: il suo pulsante resta attivo.
        self.assertContains(response, f'href="{self.sprint_results_url}"')


@override_settings(STORAGES=TEST_STORAGES)
class SprintWeekendQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#380: nella qualifica a slot ogni gruppo dice il suo premio (dal
    regolamento) e quanti piloti sono scelti; le tendine sono obbligatorie e i
    risultati delle sessioni già corse si aprono in una nuova scheda."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_multi_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_weekend_qualifying.id,
            ],
        )

    def test_each_group_shows_its_reward_from_the_rulebook(self):
        response = self.client.get(self.url)

        self.assertContains(response, "I livelli sono a scaletta")
        for rule in weekend_views.rulebook()["multichoice"]:
            with self.subTest(level=rule["label"]):
                self.assertContains(
                    response,
                    f"{rule['label']}: sconto di {rule['credit_discount']} FM sul GP"
                    f" · {rule['qualifying_points']} punti qualifica",
                )

    def test_every_select_is_required(self):
        response = self.client.get(self.url)

        total = sum(rules.MULTI_CHOICE_SLOT_SIZES.values())
        self.assertContains(response, "data-dedupe required", count=total)
        self.assertContains(response, "fantaApp/js/slot-count.js")

    def test_counters_start_from_the_saved_choices(self):
        PlayerQualifyingMultiChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.sprint_weekend_qualifying,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            selection_slot="q1_pass",
        )

        response = self.client.get(self.url)

        size = rules.MULTI_CHOICE_SLOT_SIZES["q1_pass"]
        self.assertContains(
            response, f'<span data-slot-count="drivers_q1_pass">1</span>/{size}'
        )
        self.assertContains(
            response, '<span data-slot-count="drivers_q3_top3">0</span>'
        )

    def test_results_open_in_a_new_tab(self):
        response = self.client.get(self.url)

        sq_url = reverse(
            "sprint_race_qualifying_results",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_qualifying.id,
            ],
        )
        self.assertContains(
            response, f'<a href="{sq_url}" target="_blank" rel="noopener"'
        )
        self.assertContains(response, "Risultati Qualifiche Sprint ↗")


@override_settings(STORAGES=TEST_STORAGES)
class SprintWeekendQualifyingExactPicksTests(WeekendPagesFixture, TestCase):
    """#59: la qualifica a slot vuole esattamente 6/5/3 piloti, da rules.py, e
    la pagina dice lo stesso; i messaggi usano i nomi degli slot."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_multi_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_weekend_qualifying.id,
            ],
        )

    def test_rules_text_asks_for_exact_counts_from_the_rules(self):
        sizes = rules.MULTI_CHOICE_SLOT_SIZES

        response = self.client.get(self.url)

        self.assertContains(
            response,
            f"esattamente {sizes['q1_pass']} piloti che passeranno il Q1, "
            f"{sizes['q2_pass']} che passeranno il Q2 e la top {sizes['q3_top3']}",
        )
        self.assertNotContains(response, "fino a")

    def _incomplete_post(self):
        """Come il browser: tutte le tendine, due piloti nel Q1 e il resto vuoto."""
        sizes = rules.MULTI_CHOICE_SLOT_SIZES
        self.first, self.second = Driver.objects.filter(
            api_id__in=["drv-smoke-1", "drv-smoke-2"]
        ).order_by("api_id")
        return self.client.post(
            self.url,
            {
                "drivers_q1_pass": [self.first.id, self.second.id]
                + [""] * (sizes["q1_pass"] - 2),
                "drivers_q2_pass": [""] * sizes["q2_pass"],
                "drivers_q3_top3": [""] * sizes["q3_top3"],
            },
        )

    def test_too_few_drivers_lists_every_round(self):
        # #390: un messaggio solo con i mancanti di tutti i turni.
        sizes = rules.MULTI_CHOICE_SLOT_SIZES

        response = self._incomplete_post()

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f"Piloti mancanti: {sizes['q1_pass'] - 2} nel Q1, "
            f"{sizes['q2_pass']} nel Q2, {sizes['q3_top3']} nel Q3.",
        )
        self.assertContains(response, f"Mancano {sizes['q1_pass'] - 2} piloti</p>")
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())

    def test_too_few_drivers_keeps_the_submitted_choices(self):
        # #390: niente redirect, le scelte inviate restano nelle tendine e le
        # tendine vuote sono segnate.
        response = self._incomplete_post()

        self.assertContains(response, f'value="{self.first.id}" selected', count=1)
        self.assertContains(response, f'value="{self.second.id}" selected', count=1)
        self.assertContains(
            response, '<span data-slot-count="drivers_q1_pass">2</span>'
        )
        total = sum(rules.MULTI_CHOICE_SLOT_SIZES.values())
        self.assertContains(response, 'aria-invalid="true"', count=total - 2)

    def test_complete_page_has_nothing_marked(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, 'aria-invalid="true"')
        self.assertContains(
            response, 'id="missing_q1_pass" class="slot-missing"', count=1
        )
        self.assertContains(response, 'aria-describedby="missing_q3_top3"')
        self.assertContains(
            response, '<p class="slot-summary" data-slot-summary role="alert" hidden>'
        )

    def test_too_many_drivers_names_the_slot(self):
        response = self.client.post(
            self.url,
            {"drivers_q1_pass": [str(n) for n in range(1, 8)]},
            follow=True,
        )

        self.assertContains(
            response, "Hai superato il limite per «Passano il Q1»: massimo 6 piloti."
        )
        self.assertNotContains(response, "q1_pass:")
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())


@override_settings(STORAGES=TEST_STORAGES)
class SprintQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#381: nella scelta delle Qualifiche Sprint ogni turno dice le posizioni
    che servono e il premio, dal regolamento; le regole spiegano cascata, sconto
    del pronostico inserito e bonus legato alla scelta della Sprint."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_qualifying_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_qualifying.id,
            ],
        )

    def test_each_turn_shows_positions_and_reward(self):
        cuts = rules.SPRINT_SHOOTOUT_CUTS

        response = self.client.get(self.url)

        self.assertContains(response, f"Fuori dai primi {cuts['sq1']}")
        self.assertContains(response, f"P{cuts['sq1'] + 1} o oltre")
        self.assertContains(response, f"P{cuts['sq2'] + 1}–P{cuts['sq1']}")
        self.assertContains(response, f"P{cuts['sq3'] + 1}–P{cuts['sq2']}")
        for code in ("sq1", "sq2", "sq3"):
            rule = rules.SPRINT_BONUS_RULES[f"{code}_hit"]
            with self.subTest(turn=code):
                self.assertContains(
                    response, f"sconto di {rule['credit_discount']} FM sulla Sprint"
                )
        modifier = rules.SPRINT_BONUS_RULES["sq3_hit"]["points_modifier"]
        self.assertContains(response, f"+{modifier} punti sulla Sprint")
        self.assertNotContains(response, "SQ1 – eliminato")

    def test_rules_explain_cascade_and_sprint_choice(self):
        response = self.client.get(self.url)

        made = rules.SPRINT_BONUS_RULES["made"]["credit_discount"]
        self.assertContains(response, "I turni sono a cascata")
        self.assertContains(response, f"SQ1 sbagliato lo sconto è di {made} FM")
        self.assertContains(response, "Il bonus vale solo se scegli anche il")


@override_settings(STORAGES=TEST_STORAGES)
class SprintQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#188: dopo il via la scelta delle Qualifiche Sprint porta ai risultati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = self.championship.id, self.sprint_weekend.id, self.sprint_qualifying.id
        self.url = reverse("sprint_race_qualifying_choice", args=[c, w, q])
        self.results_url = reverse("sprint_race_qualifying_results", args=[c, w, q])

    def _start(self):
        self.sprint_weekend.sprint_qualifying_start = timezone.now() - timedelta(
            minutes=5
        )
        self.sprint_weekend.save()

    def test_before_the_start_the_choice_opens(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="driver_sq1"')

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"driver_sq1": driver.id})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerSprintQualifyingChoice.objects.exists())


class ResultsButtonTests(WeekendPagesFixture, TestCase):
    """#353: una sola funzione costruisce il pulsante verso i risultati di una
    sessione del weekend, gara o qualifica (#198, #199, #200)."""

    def _button(self, session, query=""):
        request = RequestFactory().get(f"/scelta/{query}")
        return weekend_views._results_button(
            request, self.championship, session.weekend, session
        )

    def test_points_to_the_results_page_of_each_session(self):
        c = self.championship.id
        cases = [
            (self.regular_qualifying, "race_qualifying_results"),
            (self.sprint_qualifying, "sprint_race_qualifying_results"),
            (self.regular_race, "regular_race_results"),
            (self.sprint_race, "sprint_race_results"),
        ]
        for session, url_name in cases:
            with self.subTest(url_name=url_name):
                url = reverse(url_name, args=[c, session.weekend_id, session.id])

                self.assertEqual(
                    self._button(session, "?from=play"),
                    {"url": f"{url}?from=play", "available": True},
                )
                self.assertEqual(self._button(session)["url"], url)

    def test_not_available_without_the_classification(self):
        self.sprint_qualifying.qualifying_entries.all().delete()
        self.sprint_race.entries.all().delete()

        self.assertFalse(self._button(self.sprint_qualifying)["available"])
        self.assertFalse(self._button(self.sprint_race)["available"])
        # Le altre sessioni hanno la classifica: restano attive.
        self.assertTrue(self._button(self.regular_qualifying)["available"])
        self.assertTrue(self._button(self.regular_race)["available"])

    def test_no_button_without_the_session(self):
        request = RequestFactory().get("/scelta/")

        self.assertIsNone(
            weekend_views._results_button(
                request, self.championship, self.regular_weekend, None
            )
        )


@override_settings(STORAGES=TEST_STORAGES)
class NextWeekendSessionsTests(WeekendPagesFixture, TestCase):
    """Prossimo weekend: pulsanti secondo lo stato della sessione (#193) e quanti
    giocatori hanno già scelto (#201)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id
        self.url = reverse("championship_next_weekend", args=[c])
        self.race_choice_url = reverse(
            "regular_race_choice", args=[c, w, self.regular_race.id]
        )
        self.qualifying_results_url = reverse(
            "race_qualifying_results", args=[c, w, self.regular_qualifying.id]
        )

    def _player(self, username, league):
        user = get_user_model().objects.create_user(
            username=username, email=f"{username}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=self.championship,
            league=league,
            player_name=username,
        )

    def test_open_sessions_lead_to_the_choice(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.race_choice_url}?from=play"')

    def test_without_the_grid_the_choice_is_switched_off(self):
        self.regular_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.race_choice_url}?from=play"')
        self.assertContains(response, "griglia non ancora disponibile")
        self.assertContains(response, 'aria-disabled="true"')

    def test_started_sessions_lead_to_the_results(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}?from=play"')
        self.assertContains(response, "Scelte chiuse")
        # La gara del weekend è ancora da scegliere.
        self.assertContains(response, f'href="{self.race_choice_url}?from=play"')

    def test_counts_who_has_chosen_in_the_league_and_in_the_championship(self):
        other_league = League.objects.create(championship=self.championship, name="B")
        teammate = self._player("compagno", self.league)
        rival = self._player("rivale", other_league)
        driver = Driver.objects.get(api_id="drv-smoke-1")
        for player in (teammate, rival):
            PlayerRaceChoice.objects.create(
                player=player, race=self.regular_race, driver=driver, spent_amount=10
            )

        response = self.client.get(self.url)

        gp = next(
            s
            for s in response.context["next_weekend"]["all_sessions"]
            if s["label"] == "Gran Premio"
        )
        self.assertEqual((gp["chosen_league"], gp["chosen_total"]), (1, 2))
        self.assertEqual(
            response.context["choice_counts"], {"league_size": 2, "total": 3}
        )
        # Dentro il link alle scelte di tutti (#285) il numero prende il suo colore.
        self.assertContains(response, "<strong>1/2</strong> nella tua lega")
        self.assertContains(response, "2/3 nel campionato")
        # Solo numeri: nessun nome di chi ha scelto.
        self.assertNotContains(response, "rivale")

    def test_queries_do_not_grow_with_the_players(self):
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)
        for n in range(3):
            self._player(f"extra{n}", self.league)
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))

    def _weekend_with_sprint_qualifying_without_time(self, race_start):
        # Come R7 nel calendario di sviluppo (#242): weekend regular con una
        # Sprint Qualifying che non ha orario.
        weekend = Weekend.objects.create(
            circuit=self.regular_weekend.circuit,
            event_name="GP Senza Orario",
            round_number=0,
            season=2026,
            weekend_type="regular",
            qualifying_start=race_start and race_start - timedelta(days=1),
            race_start=race_start,
        )
        Qualifying.objects.create(weekend=weekend, type="sprint")
        Qualifying.objects.create(weekend=weekend, type="regular")
        Race.objects.create(weekend=weekend, type="regular")
        return weekend

    def test_a_session_without_time_does_not_keep_a_past_weekend_open(self):
        past = self._weekend_with_sprint_qualifying_without_time(
            timezone.now() - timedelta(days=30)
        )

        response = self.client.get(self.url)

        self.assertEqual(
            response.context["next_weekend"]["weekend"], self.regular_weekend
        )
        self.assertNotIn(
            past, [w["weekend"] for w in response.context["open_weekends"]]
        )

    def test_without_the_gp_time_the_weekend_stays_open(self):
        # Calendario non ancora completo: il weekend resta da giocare.
        undated = self._weekend_with_sprint_qualifying_without_time(None)

        response = self.client.get(self.url)

        self.assertEqual(response.context["next_weekend"]["weekend"], undated)


@override_settings(STORAGES=TEST_STORAGES)
class SaturdayQualifyingResultsTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#195: risultati della qualifica del sabato, con il proprio pronostico."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_results",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )

    def _pick(self, api_id="drv-smoke-1"):
        PlayerQualifyingChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.regular_qualifying,
            driver=Driver.objects.get(api_id=api_id),
        )

    def _started(self, ago):
        self.regular_qualifying.qualifying_entries.all().delete()
        self.regular_weekend.qualifying_start = timezone.now() - ago
        self.regular_weekend.save()

    def test_shows_classification_and_the_pick(self):
        self._pick()

        response = self.client.get(self.url)

        self.assertContains(response, "1:21.123")
        pick = response.context["pick"]
        rule = bonuses.get_regular_qualifying_bonus_rule(1)
        self.assertEqual(pick["position"], 1)
        self.assertEqual(pick["qualifying_points"], rule["qualifying_points"])
        # Sconto e moltiplicatore seguono la griglia del GP (P1 nel fixture).
        self.assertEqual(pick["grid_position"], 1)
        self.assertEqual(pick["credit_change"], rule["credit_change"])
        self.assertContains(response, "Punti qualifica")
        self.assertContains(response, "Griglia del Gran Premio")

    def test_without_a_pick_says_so(self):
        response = self.client.get(self.url)

        self.assertContains(response, "Nessuna scelta per questa qualifica.")

    def test_during_the_session_says_qualifying_in_progress(self):
        self._pick()
        self._started(timedelta(hours=1, minutes=59))
        # During the session there is no Grand Prix grid yet
        RaceStartingGrid.objects.filter(race=self.regular_race).delete()

        response = self.client.get(self.url)

        self.assertContains(response, "Qualifica in corso")
        self.assertContains(response, "Smoke1")
        self.assertNotContains(response, "Punti qualifica")

    def test_after_two_hours_without_results_says_not_published(self):
        self._started(timedelta(hours=2, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.regular_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse(
                "weekend_details",
                args=[self.championship.id, self.regular_weekend.id],
            ),
            fetch_redirect_response=False,
        )

    def test_non_players_see_only_the_classification(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, "1:21.123")
        self.assertNotContains(response, "Il tuo pronostico")

    def test_with_the_grid_the_classification_follows_it(self):
        # Smoke1 on pole, then a penalty drops him behind Smoke2
        smoke1, smoke2 = (Driver.objects.get(api_id=f"drv-smoke-{n}") for n in (1, 2))
        RaceStartingGrid.objects.filter(race=self.regular_race, driver=smoke1).update(position=3)
        RaceStartingGrid.objects.filter(race=self.regular_race, driver=smoke2).update(position=1)

        response = self.client.get(self.url)

        self.assertTrue(response.context["has_grid"])
        self.assertEqual([r.driver for r in response.context["results"]], [smoke2, smoke1])
        self.assertContains(response, "▼ penalità")

    def test_without_the_grid_the_classification_follows_the_qualifying(self):
        RaceStartingGrid.objects.filter(race=self.regular_race).delete()

        response = self.client.get(self.url)

        self.assertFalse(response.context["has_grid"])
        self.assertEqual([r.position for r in response.context["results"]], [1, 2])
        self.assertNotContains(response, "▼ penalità")


@override_settings(STORAGES=TEST_STORAGES)
class SprintWeekendQualifyingResultsTests(WeekendPagesFixture, TestCase):
    """#196: qualifica a slot dei weekend sprint. Livelli a cascata sulla
    classifica (punti qualifica) e sulla griglia del GP (sconto e moltiplicatore)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_results",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_weekend_qualifying.id,
            ],
        )
        team = Team.objects.create(
            name="Scuderia Slot", short_name="SLT", api_id="team-slot", nationality="IT"
        )
        drivers = [
            Driver.objects.create(
                first_name=f"Slot{n}",
                last_name=f"Pilota{n:02d}",
                number=40 + n,
                short_name=f"S{n:02d}",
                team=team,
                season=2026,
                api_id=f"drv-slot-{n}",
            )
            for n in range(1, 15)
        ]
        q1, q2, q3 = drivers[:6], drivers[6:11], drivers[11:]
        player = ChampionshipPlayer.objects.get(user=self.user)
        lap = timedelta(minutes=1, seconds=20)
        for position, driver in enumerate(drivers, start=1):
            # In classifica tutti i pronostici di Q1 e Q2 passano il Q1 (tempo in
            # Q2), nessuno passa il Q2 (niente tempo in Q3): livello Q1.
            QualifyingResult.objects.create(
                qualifying=self.sprint_weekend_qualifying,
                driver=driver,
                position=position,
                q1_time=lap,
                q2_time=lap if driver in q1 + q2 else None,
            )
        for slot, slot_drivers in (("q1_pass", q1), ("q2_pass", q2), ("q3_top3", q3)):
            for driver in slot_drivers:
                PlayerQualifyingMultiChoice.objects.create(
                    player=player,
                    qualifying=self.sprint_weekend_qualifying,
                    driver=driver,
                    selection_slot=slot,
                )
        # Sulla griglia del GP i Q2 partono nei primi 10 e i Q1 entro il 16°,
        # ma la top 3 è sbagliata: livello Q2.
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        grid_order = q2 + q1 + q3
        for position, driver in enumerate(grid_order, start=1):
            RaceStartingGrid.objects.create(race=gp, driver=driver, position=position)

    def test_levels_follow_the_classification_and_the_grid(self):
        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(
            pick["qualifying_ticks"], [("Q1", True), ("Q2", False), ("Top 3", False)]
        )
        self.assertEqual(
            pick["grid_ticks"], [("Q1", True), ("Q2", True), ("Top 3", False)]
        )
        # #166: points, discount and multiplier all follow the grid level (Q2)
        rule = bonuses.get_qualifying_multichoice_bonus_rule("q2_pass")
        self.assertEqual(pick["qualifying_points"], rule["qualifying_points"])
        self.assertEqual(pick["credit_discount"], rule["credit_discount"])
        self.assertEqual(pick["points_multiplier"], rule["points_multiplier"])
        self.assertContains(response, "Passano il Q1")
        self.assertContains(response, "Pilota01")
        self.assertContains(response, "In qualifica")

    def test_without_the_grid_the_gp_bonus_waits(self):
        RaceStartingGrid.objects.filter(race__weekend=self.sprint_weekend).delete()

        response = self.client.get(self.url)

        self.assertFalse(response.context["pick"]["grid_available"])
        self.assertContains(response, "si conoscono con la griglia di partenza")

    def test_without_a_pick_says_so(self):
        PlayerQualifyingMultiChoice.objects.all().delete()

        response = self.client.get(self.url)

        self.assertContains(response, "Nessuna scelta per questa qualifica.")


@override_settings(STORAGES=TEST_STORAGES)
class SprintQualifyingResultsTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#197: risultati delle Qualifiche Sprint. Esiti dei tre slot a cascata dal
    livello del servizio, sulla griglia della Sprint, e bonus sulla Sprint."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_qualifying_results",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_qualifying.id,
            ],
        )
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        team = Team.objects.create(
            name="Scuderia Shootout",
            short_name="SHO",
            api_id="team-shootout",
            nationality="IT",
        )
        # Griglia della Sprint di 22 piloti. Le posizioni usate nei test valgono
        # con le fasce di oggi e con quelle del 2026 (#257): P18 fuori in SQ1,
        # P12 fuori in SQ2, P8 fra 6 e 10, P1-P3 mai indovinati.
        RaceStartingGrid.objects.filter(race=self.sprint_race).delete()
        self.by_grid = {}
        for position in range(1, 23):
            driver = Driver.objects.create(
                first_name=f"Shoot{position}",
                last_name=f"Griglia{position:02d}",
                number=60 + position,
                short_name=f"G{position:02d}",
                team=team,
                season=2026,
                api_id=f"drv-shootout-{position}",
            )
            RaceStartingGrid.objects.create(
                race=self.sprint_race, driver=driver, position=position
            )
            self.by_grid[position] = driver

    def _pick(self, **positions):
        """Un pronostico per slot: _pick(sq1=18, sq2=12) sceglie i piloti in
        quelle caselle della griglia Sprint."""
        for slot, position in positions.items():
            PlayerSprintQualifyingChoice.objects.create(
                player=self.player,
                qualifying=self.sprint_qualifying,
                driver=self.by_grid[position],
                selection_slot=slot,
            )

    def _started(self, ago):
        self.sprint_qualifying.qualifying_entries.all().delete()
        self.sprint_weekend.sprint_qualifying_start = timezone.now() - ago
        self.sprint_weekend.save()

    def test_three_slots_hit(self):
        self._pick(sq1=18, sq2=12, sq3=8)

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(pick["ticks"], [("SQ1", True), ("SQ2", True), ("SQ3", True)])
        rule = bonuses.get_qualifying_sprint_bonus_rule("sq3_hit")
        self.assertEqual(pick["points_modifier"], rule["points_modifier"])
        self.assertEqual(pick["credit_discount"], rule["credit_discount"])
        self.assertEqual([s["grid_position"] for s in pick["slots"]], [18, 12, 8])
        self.assertContains(response, "Griglia della Sprint: P18")
        # #381: the positions of each turn, as in the choice page
        for label in ("P17 o oltre", "P11–P16", "P6–P10"):
            self.assertContains(response, f'<p class="label">{label}</p>')
        self.assertNotContains(response, "eliminato")
        self.assertContains(response, "Punti bonus sulla Sprint")

    def test_the_cascade_stops_at_the_first_miss(self):
        self._pick(sq1=18, sq2=12, sq3=2)

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(pick["ticks"], [("SQ1", True), ("SQ2", True), ("SQ3", False)])
        self.assertEqual([s["hit"] for s in pick["slots"]], [True, True, False])
        rule = bonuses.get_qualifying_sprint_bonus_rule("sq2_hit")
        self.assertEqual(pick["points_modifier"], rule["points_modifier"])

    # Il servizio valuta ancora i tre slot separatamente (cascata del backend da
    # fare). Il giorno della correzione questo test diventa un «successo
    # inatteso» e fallisce: si toglie il decoratore.
    @expectedFailure
    def test_sq3_without_sq1_hits_nothing(self):
        self._pick(sq1=1, sq2=12, sq3=8)

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(
            pick["ticks"], [("SQ1", False), ("SQ2", False), ("SQ3", False)]
        )
        self.assertEqual(pick["points_modifier"], 0)

    def test_without_the_sprint_grid_the_outcome_waits(self):
        self._pick(sq1=18, sq2=12, sq3=8)
        RaceStartingGrid.objects.filter(race=self.sprint_race).delete()

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertFalse(pick["grid_available"])
        self.assertIsNone(pick["ticks"])
        self.assertEqual([s["hit"] for s in pick["slots"]], [None, None, None])
        self.assertContains(response, "Esiti e bonus sono in arrivo")
        self.assertNotContains(response, "Punti bonus sulla Sprint")

    def test_without_a_pick_says_so(self):
        response = self.client.get(self.url)

        self.assertIsNone(response.context["pick"])
        self.assertContains(response, "Nessun pronostico per queste Qualifiche Sprint.")
        self.assertNotContains(response, "Punti bonus sulla Sprint")

    def test_an_empty_slot_says_so(self):
        self._pick(sq1=18)

        response = self.client.get(self.url)

        drivers = [s["driver"] for s in response.context["pick"]["slots"]]
        self.assertEqual(drivers, [self.by_grid[18], None, None])
        self.assertContains(response, "Nessun pronostico</p>", count=2)

    def test_picked_drivers_are_marked_in_the_classification(self):
        smoke1 = Driver.objects.get(api_id="drv-smoke-1")
        PlayerSprintQualifyingChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_qualifying,
            driver=smoke1,
            selection_slot="sq2",
        )

        response = self.client.get(self.url)

        self.assertContains(response, "1:31.456")
        self.assertContains(response, "Tuo · P11–P16")
        self.assertContains(response, "row-selected", count=1)

    def test_during_the_session_says_qualifying_in_progress(self):
        self._pick(sq1=18)
        self._started(timedelta(hours=1, minutes=59))

        response = self.client.get(self.url)

        self.assertContains(response, "Qualifica in corso")
        self.assertContains(response, "Griglia18")

    def test_after_two_hours_without_results_says_not_published(self):
        self._started(timedelta(hours=2, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.sprint_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse(
                "weekend_details",
                args=[self.championship.id, self.sprint_weekend.id],
            ),
            fetch_redirect_response=False,
        )

    def test_non_players_see_only_the_classification(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, "1:31.456")
        self.assertNotContains(response, "Il tuo pronostico")

    def test_the_results_bar_marks_the_sprint_qualifying(self):
        response = self.client.get(self.url)

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertTrue(bar["Qualifiche Sprint"]["active"])

    def test_with_the_grid_the_classification_follows_it(self):
        # Smoke1 first in the shootout, then a penalty drops him behind Smoke2
        smoke1, smoke2 = (Driver.objects.get(api_id=f"drv-smoke-{n}") for n in (1, 2))
        RaceStartingGrid.objects.create(race=self.sprint_race, driver=smoke1, position=23)
        RaceStartingGrid.objects.create(race=self.sprint_race, driver=smoke2, position=1)

        response = self.client.get(self.url)

        self.assertTrue(response.context["has_grid"])
        self.assertEqual([r.driver for r in response.context["results"]], [smoke2, smoke1])
        self.assertContains(response, "▼ penalità")


@override_settings(STORAGES=TEST_STORAGES)
class GrandPrixAllChoicesTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#203: scelte di tutti i giocatori nel GP. Prima del via solo quanti hanno
    scelto; dal via una riga per giocatore, filtro per lega e colonne ordinabili."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_all_choices",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.d1 = Driver.objects.get(api_id="drv-smoke-1")
        self.d2 = Driver.objects.get(api_id="drv-smoke-2")
        self.other_league = League.objects.create(
            championship=self.championship, name="Altra"
        )

    def _player(self, name, league):
        user = get_user_model().objects.create_user(
            username=name, email=f"{name}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user, championship=self.championship, league=league, player_name=name
        )

    def _choose(self, player, spent=(30, 20)):
        PlayerRaceChoice.objects.create(
            player=player,
            race=self.regular_race,
            driver=self.d1,
            spent_amount=spent[0],
            is_pupillo=True,
        )
        PlayerRaceChoice.objects.create(
            player=player, race=self.regular_race, driver=self.d2, spent_amount=spent[1]
        )

    def _start(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

    def test_before_the_start_only_the_count(self):
        self._choose(self.me)
        self._choose(self._player("bruno", self.league))

        response = self.client.get(self.url)

        self.assertContains(response, "si vedono dal via")
        self.assertContains(response, "<strong class=\"text-ink\">2/2</strong>")
        self.assertNotContains(response, "Smoke2")
        self.assertNotIn("rows", response.context)

    def test_from_the_start_every_player_of_the_league(self):
        self._start()
        self._choose(self.me)
        self._player("bruno", self.league)  # non ha scelto
        self._player("carla", self.other_league)

        response = self.client.get(self.url)

        names = [row["player"].player_name for row in response.context["rows"]]
        self.assertEqual(names, ["bruno", "Giocatore"])  # la propria lega
        self.assertContains(response, "★ Pilota1 Smoke1")
        self.assertContains(response, "Nessuna scelta")
        self.assertContains(response, "row-selected")
        self.assertEqual(response.context["rows"][1]["spent"], 50)

    def test_all_leagues_and_sorting(self):
        self._start()
        self._choose(self.me, spent=(10, 0))
        self._choose(self._player("carla", self.other_league), spent=(40, 30))
        PlayerRaceResult.objects.create(
            player=self.me,
            race=self.regular_race,
            credit_spent=10,
            fia_points=25,
            point_multiplier=2.0,
            total_points=50.0,
        )

        by_spent = self.client.get(self.url + "?league=all&sort=spent")
        by_points = self.client.get(self.url + "?league=all&sort=points")

        names = lambda r: [row["player"].player_name for row in r.context["rows"]]
        self.assertEqual(names(by_spent), ["carla", "Giocatore"])
        # Senza punti calcolati si va in fondo.
        self.assertEqual(names(by_points), ["Giocatore", "carla"])
        # Al massimo due decimali, senza zeri inutili (#270).
        self.assertContains(by_points, "×2</td>")

    def test_only_players_and_managers(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse("championship_dashboard", args=[self.championship.id]),
            fetch_redirect_response=False,
        )

    def test_queries_do_not_grow_with_the_players(self):
        self._start()
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)
        for n in range(3):
            self._choose(self._player(f"extra{n}", self.league))
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class SprintAllChoicesTests(WeekendPagesFixture, TestCase):
    """#204: scelte di tutti i giocatori nella Sprint, con i soli punti della
    gara (il bonus delle Qualifiche Sprint ha la sua pagina, #207)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_all_choices",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )
        self.me = ChampionshipPlayer.objects.get(user=self.user)

    def test_before_the_start_only_the_count(self):
        response = self.client.get(self.url)

        self.assertContains(response, "si vedono dal via della Sprint")
        self.assertNotIn("rows", response.context)

    def test_from_the_start_the_race_points_without_the_bonus(self):
        self.sprint_weekend.sprint_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()
        PlayerRaceChoice.objects.create(
            player=self.me,
            race=self.sprint_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=50,
        )
        PlayerRaceResult.objects.create(
            player=self.me,
            race=self.sprint_race,
            credit_spent=50,
            fia_points=8,
            point_modifier=2,
            total_points=10.0,
        )

        response = self.client.get(self.url)

        row = response.context["rows"][0]
        self.assertEqual((row["spent"], row["points"]), (50, 8))
        self.assertContains(response, "Scelte dei giocatori · Sprint")
        self.assertContains(response, "Il bonus delle Qualifiche Sprint non è compreso")
        self.assertNotContains(response, "Molt.")


@override_settings(STORAGES=TEST_STORAGES)
class SaturdayQualifyingAllChoicesTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#205: scelte di tutti i giocatori nelle Qualifiche del sabato. Posizione e
    punti qualifica dalla classifica, sconto e moltiplicatore dalla griglia del GP."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_all_choices",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.d1 = Driver.objects.get(api_id="drv-smoke-1")
        self.d2 = Driver.objects.get(api_id="drv-smoke-2")

    def _player(self, name, league=None):
        user = get_user_model().objects.create_user(
            username=name, email=f"{name}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=self.championship,
            league=league or self.league,
            player_name=name,
        )

    def _choose(self, player, driver):
        PlayerQualifyingChoice.objects.create(
            player=player, qualifying=self.regular_qualifying, driver=driver
        )

    def _start(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

    def test_before_the_start_only_the_count(self):
        self._choose(self.me, self.d1)
        self._player("bruno")

        response = self.client.get(self.url)

        self.assertContains(response, "si vedono dal via delle Qualifiche")
        self.assertContains(response, '<strong class="text-ink">1/2</strong>')
        self.assertNotContains(response, "Smoke1")
        self.assertNotIn("rows", response.context)

    def test_position_from_the_classification_points_and_bonus_from_the_grid(self):
        self._start()
        self._choose(self.me, self.d2)  # P2 in qualifica
        self._player("bruno")  # non ha scelto
        # Penalità di un altro: in griglia il pilota scelto parte primo.
        RaceStartingGrid.objects.filter(race=self.regular_race, driver=self.d1).update(
            position=3
        )
        RaceStartingGrid.objects.filter(race=self.regular_race, driver=self.d2).update(
            position=1
        )

        response = self.client.get(self.url)

        rows = {row["player"].player_name: row for row in response.context["rows"]}
        mine = rows["Giocatore"]
        from_classification = bonuses.get_regular_qualifying_bonus_rule(2)
        from_grid = bonuses.get_regular_qualifying_bonus_rule(1)
        self.assertEqual(mine["position"], 2)
        self.assertNotEqual(
            from_classification["qualifying_points"], from_grid["qualifying_points"]
        )
        # #166: the qualifying points follow the grid too
        self.assertEqual(mine["qualifying_points"], from_grid["qualifying_points"])
        self.assertEqual(mine["grid_position"], 1)
        self.assertEqual(mine["credit_change"], from_grid["credit_change"])
        self.assertEqual(mine["points_multiplier"], from_grid["points_multiplier"])
        # Gli stessi numeri del proprio pronostico nei risultati (#195).
        self.assertEqual(
            mine["credit_change"],
            bonuses.get_regular_qualifying_choice_bonus(
                player=self.me, qualifying=self.regular_qualifying
            )["credit_change"],
        )
        self.assertIsNone(rows["bruno"]["driver"])
        self.assertContains(response, "Pilota2 Smoke2")
        self.assertContains(response, "Nessuna scelta")
        self.assertContains(response, "row-selected")

    def test_while_results_are_missing_dashes(self):
        self._start()
        self._choose(self.me, self.d1)
        self.regular_qualifying.qualifying_entries.all().delete()
        RaceStartingGrid.objects.filter(race=self.regular_race).delete()

        response = self.client.get(self.url)

        row = response.context["rows"][0]
        self.assertEqual(row["driver"], self.d1)
        self.assertIsNone(row["qualifying_points"])
        self.assertIsNone(row["points_multiplier"])
        self.assertContains(response, "(non ancora pubblicata)", count=2)

    def test_sorting_by_qualifying_points(self):
        self._start()
        self._choose(self.me, self.d1)  # P1
        self._choose(self._player("ada"), self.d2)  # P2
        self._player("zeno")  # non ha scelto: sempre in fondo

        by_name = self.client.get(self.url)
        by_points = self.client.get(self.url + "?sort=points")
        by_points_asc = self.client.get(self.url + "?sort=points&dir=asc")

        names = lambda r: [row["player"].player_name for row in r.context["rows"]]
        self.assertEqual(names(by_name), ["ada", "Giocatore", "zeno"])
        self.assertEqual(names(by_points), ["Giocatore", "ada", "zeno"])
        self.assertEqual(names(by_points_asc), ["ada", "Giocatore", "zeno"])
        # Pagina in italiano: virgola decimale.
        self.assertContains(by_points, "×1,7")

    def test_only_players_and_managers(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse("championship_dashboard", args=[self.championship.id]),
            fetch_redirect_response=False,
        )

    def test_queries_do_not_grow_with_the_players(self):
        self._start()
        self._choose(self.me, self.d1)
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)
        for n in range(3):
            self._choose(self._player(f"extra{n}"), self.d2)
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class SprintWeekendQualifyingAllChoicesTests(WeekendPagesFixture, TestCase):
    """#206: scelte di tutti nella qualifica a slot dei weekend sprint. Solo gli
    esiti, a cascata sulla classifica (punti) e sulla griglia del GP (sconto e
    moltiplicatore), come nei risultati (#196)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.qualifying = self.sprint_weekend_qualifying
        self.url = reverse(
            "race_qualifying_all_choices",
            args=[self.championship.id, self.sprint_weekend.id, self.qualifying.id],
        )
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        team = Team.objects.create(
            name="Scuderia Slot", short_name="SLT", api_id="team-slot", nationality="IT"
        )
        drivers = [
            Driver.objects.create(
                first_name=f"Slot{n}",
                last_name=f"Pilota{n:02d}",
                number=40 + n,
                short_name=f"S{n:02d}",
                team=team,
                season=2026,
                api_id=f"drv-slot-{n}",
            )
            for n in range(1, 15)
        ]
        self.slots = {
            "q1_pass": drivers[:6],
            "q2_pass": drivers[6:11],
            "q3_top3": drivers[11:],
        }
        passed_q1 = self.slots["q1_pass"] + self.slots["q2_pass"]
        lap = timedelta(minutes=1, seconds=20)
        for position, driver in enumerate(drivers, start=1):
            # In classifica: tutti i Q1 e i Q2 passano il Q1, nessuno il Q2.
            QualifyingResult.objects.create(
                qualifying=self.qualifying,
                driver=driver,
                position=position,
                q1_time=lap,
                q2_time=lap if driver in passed_q1 else None,
            )
        # Sulla griglia del GP i Q2 nei primi 10, i Q1 entro il 16°, la top 3
        # sbagliata: livello Q2.
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        grid_order = (
            self.slots["q2_pass"] + self.slots["q1_pass"] + self.slots["q3_top3"]
        )
        for position, driver in enumerate(grid_order, start=1):
            RaceStartingGrid.objects.create(race=gp, driver=driver, position=position)

    def _player(self, name):
        user = get_user_model().objects.create_user(
            username=name, email=f"{name}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=self.championship,
            league=self.league,
            player_name=name,
        )

    def _choose(self, player, slots=("q1_pass", "q2_pass", "q3_top3")):
        for slot in slots:
            for driver in self.slots[slot]:
                PlayerQualifyingMultiChoice.objects.create(
                    player=player,
                    qualifying=self.qualifying,
                    driver=driver,
                    selection_slot=slot,
                )

    def _start(self):
        self.sprint_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()

    def test_before_the_start_only_the_count(self):
        self._choose(self.me)
        self._player("bruno")

        response = self.client.get(self.url)

        self.assertContains(response, "si vedono dal via delle Qualifiche")
        self.assertContains(response, '<strong class="text-ink">1/2</strong>')
        self.assertNotIn("rows", response.context)

    def test_levels_from_the_classification_and_the_grid_without_drivers(self):
        self._start()
        self._choose(self.me)
        self._player("bruno")  # non ha scelto

        response = self.client.get(self.url)

        rows = {row["player"].player_name: row for row in response.context["rows"]}
        mine = rows["Giocatore"]
        self.assertEqual(
            mine["qualifying_ticks"], [("Q1", True), ("Q2", False), ("Top 3", False)]
        )
        # #166: the qualifying points follow the grid level (Q2)
        q2_rule = bonuses.get_qualifying_multichoice_bonus_rule("q2_pass")
        self.assertEqual(mine["qualifying_points"], q2_rule["qualifying_points"])
        self.assertEqual(
            mine["grid_ticks"], [("Q1", True), ("Q2", True), ("Top 3", False)]
        )
        # Gli stessi numeri del servizio che applica lo sconto sul GP.
        service = bonuses.get_qualifying_multichoice_bonus(
            player=self.me, qualifying=self.qualifying
        )
        self.assertEqual(mine["credit_discount"], service["credit_discount"])
        self.assertEqual(mine["points_multiplier"], service["points_multiplier"])
        self.assertFalse(rows["bruno"]["chose"])
        self.assertContains(response, "Nessuna scelta")
        self.assertContains(response, "badge-ok")
        # Solo gli esiti: i piloti scelti non si vedono.
        self.assertNotContains(response, "Pilota01")

    def test_while_results_are_missing_dashes(self):
        self._start()
        self._choose(self.me)
        self.qualifying.qualifying_entries.all().delete()
        RaceStartingGrid.objects.filter(race__weekend=self.sprint_weekend).delete()

        response = self.client.get(self.url)

        row = response.context["rows"][0]
        self.assertTrue(row["chose"])
        self.assertIsNone(row["qualifying_ticks"])
        self.assertIsNone(row["credit_discount"])
        self.assertContains(response, "(non ancora pubblicata)", count=2)

    def test_sorting_by_discount(self):
        self._start()
        self._choose(self.me)  # livello Q2 in griglia
        self._choose(self._player("ada"), slots=("q1_pass",))  # slot incompleti
        self._player("zeno")  # non ha scelto: sempre in fondo

        response = self.client.get(self.url + "?sort=discount")

        names = [row["player"].player_name for row in response.context["rows"]]
        self.assertEqual(names, ["Giocatore", "ada", "zeno"])

    def test_queries_do_not_grow_with_the_players(self):
        self._start()
        self._choose(self.me)
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)
        for n in range(3):
            self._choose(self._player(f"extra{n}"))
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class WeekendAllChoicesTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#208: riepilogo del weekend per giocatore. Somme di fantamilioni, punti e
    punti qualifica, uguali alle pagine delle sessioni; dettaglio per sessione;
    le sessioni non iniziate restano «da disputare» senza dati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.d1 = Driver.objects.get(api_id="drv-smoke-1")
        self.d2 = Driver.objects.get(api_id="drv-smoke-2")
        self.sprint_gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")

    def _url(self, weekend):
        return reverse("weekend_all_choices", args=[self.championship.id, weekend.id])

    def _player(self, name):
        user = get_user_model().objects.create_user(
            username=name, email=f"{name}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=self.championship,
            league=self.league,
            player_name=name,
        )

    def _gp_choice(self, player, race, spent=(30, 20)):
        PlayerRaceChoice.objects.create(
            player=player, race=race, driver=self.d1, spent_amount=spent[0]
        )
        PlayerRaceChoice.objects.create(
            player=player, race=race, driver=self.d2, spent_amount=spent[1]
        )

    def test_before_the_first_session_only_the_counts(self):
        PlayerQualifyingChoice.objects.create(
            player=self.me, qualifying=self.regular_qualifying, driver=self.d1
        )
        self._player("bruno")

        response = self.client.get(self._url(self.regular_weekend))

        self.assertContains(response, "si vedono dal via delle Qualifiche")
        self.assertContains(
            response, 'Qualifiche <strong class="text-ink">1/2</strong>'
        )
        self.assertContains(
            response, 'Gran Premio <strong class="text-ink">0/2</strong>'
        )
        self.assertNotIn("rows", response.context)

    def test_sessions_not_started_give_no_data(self):
        # Qualifiche iniziate, Gran Premio ancora da correre: la scelta del GP
        # c'è ma non si vede, nemmeno nei fantamilioni.
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        PlayerQualifyingChoice.objects.create(
            player=self.me, qualifying=self.regular_qualifying, driver=self.d1
        )
        self._gp_choice(self.me, self.regular_race)

        response = self.client.get(self._url(self.regular_weekend))

        row = response.context["rows"][0]
        self.assertIsNone(row["spent"])
        self.assertEqual(
            row["qualifying_points"],
            bonuses.get_regular_qualifying_bonus_rule(1)["qualifying_points"],
        )
        gp = row["sessions"][1]
        self.assertEqual((gp["label"], gp["started"]), ("Gran Premio", False))
        self.assertNotIn("spent", gp)
        self.assertContains(response, "da disputare")
        self.assertNotContains(response, "50 FM")

    def test_sprint_weekend_sums_match_the_session_pages(self):
        past = timezone.now() - timedelta(days=1)
        self.sprint_weekend.sprint_qualifying_start = past - timedelta(days=1)
        self.sprint_weekend.sprint_start = past - timedelta(hours=20)
        self.sprint_weekend.qualifying_start = past - timedelta(hours=18)
        self.sprint_weekend.race_start = past
        self.sprint_weekend.save()
        PlayerSprintQualifyingChoice.objects.create(
            player=self.me,
            qualifying=self.sprint_qualifying,
            driver=self.d1,
            selection_slot="sq1",
        )
        PlayerRaceChoice.objects.create(
            player=self.me, race=self.sprint_race, driver=self.d1, spent_amount=40
        )
        PlayerRaceResult.objects.create(
            player=self.me,
            race=self.sprint_race,
            credit_spent=40,
            fia_points=8,
            point_modifier=2,
            total_points=10.0,
        )
        self._gp_choice(self.me, self.sprint_gp)
        PlayerRaceResult.objects.create(
            player=self.me,
            race=self.sprint_gp,
            credit_spent=50,
            fia_points=25,
            point_multiplier=1.2,
            total_points=30.0,
        )
        self._player("bruno")  # non ha scelto

        response = self.client.get(self._url(self.sprint_weekend))

        rows = {row["player"].player_name: row for row in response.context["rows"]}
        mine = rows["Giocatore"]
        labels = [s["label"] for s in mine["sessions"]]
        self.assertEqual(
            labels, ["Qualifiche Sprint", "Sprint", "Qualifiche", "Gran Premio"]
        )
        sq, sprint, _, gp = mine["sessions"]
        self.assertEqual(sq["bonus"], 2)
        self.assertEqual(sprint["points"], 8)
        # Le pagine delle gare (#203, #204) danno gli stessi numeri.
        args = [self.championship.id, self.sprint_weekend.id]
        sprint_page = self.client.get(
            reverse("sprint_race_all_choices", args=args + [self.sprint_race.id])
        )
        gp_page = self.client.get(
            reverse("regular_race_all_choices", args=args + [self.sprint_gp.id])
        )
        mine_in = lambda page: next(
            row for row in page.context["rows"] if row["player"] == self.me
        )
        sprint_row, gp_row = mine_in(sprint_page), mine_in(gp_page)
        self.assertEqual(mine["spent"], sprint_row["spent"] + gp_row["spent"])
        self.assertEqual(
            mine["points"], sprint_row["points"] + sq["bonus"] + gp_row["points"]
        )
        # E le classifiche sommano i total_points.
        self.assertEqual(mine["points"], 40)
        self.assertIsNone(rows["bruno"]["points"])
        self.assertContains(response, "Nessuna scelta")
        self.assertContains(response, "+2")

    def test_details_open_without_javascript(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self._url(self.regular_weekend))

        # Il pulsante parte nascosto: lo mostra expand-rows.js.
        self.assertContains(response, f'aria-controls="sessions-{self.me.id}"')
        self.assertContains(response, "data-expand")
        self.assertContains(response, " hidden>")
        self.assertContains(response, "expand-rows.js")

    def test_only_players_and_managers(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self._url(self.regular_weekend))

        self.assertRedirects(
            response,
            reverse("championship_dashboard", args=[self.championship.id]),
            fetch_redirect_response=False,
        )

    def test_queries_do_not_grow_with_the_players(self):
        self.sprint_weekend.sprint_qualifying_start = timezone.now() - timedelta(
            hours=1
        )
        self.sprint_weekend.save()
        url = self._url(self.sprint_weekend)
        with CaptureQueriesContext(connection) as few:
            self.client.get(url)
        for n in range(3):
            self._gp_choice(self._player(f"extra{n}"), self.sprint_race)
        with CaptureQueriesContext(connection) as many:
            self.client.get(url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class PointsDecimalsTests(WeekendPagesFixture, TestCase):
    """#270: i punti del GP sono punti F1 × moltiplicatore in virgola mobile
    (26 × 1,3 = 33,800000000000004): le pagine ne mostrano al massimo due
    decimali, arrotondati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.regular_weekend.race_start = timezone.now() - timedelta(days=1)
        self.regular_weekend.save()
        me = ChampionshipPlayer.objects.get(user=self.user)
        PlayerRaceChoice.objects.create(
            player=me,
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=50,
        )
        PlayerRaceResult.objects.create(
            player=me,
            race=self.regular_race,
            credit_spent=50,
            fia_points=26,
            point_multiplier=1.3,
            total_points=26 * 1.3,
        )
        self.args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_race.id,
        ]

    def test_all_choices_of_the_grand_prix(self):
        response = self.client.get(reverse("regular_race_all_choices", args=self.args))

        self.assertContains(response, "33,8</td>")
        self.assertContains(response, "×1,3</td>")
        self.assertNotContains(response, "33,800")

    def test_grand_prix_results(self):
        response = self.client.get(reverse("regular_race_results", args=self.args))

        self.assertContains(response, "33,8</dd>")
        self.assertNotContains(response, "33,800")

    def test_the_filter(self):
        template = Template("{% load numbers %}{{ value|decimals }}")
        cases = [
            (26 * 1.3, "33,8"),
            (12.0, "12"),
            (39.6, "39,6"),
            (1.25, "1,25"),
            (33.7999999999, "33,8"),  # arrotonda, non tronca
            (1500, "1500"),
            (None, ""),
        ]
        with translation.override("it"):
            for value, expected in cases:
                self.assertEqual(
                    template.render(Context({"value": value})), expected, value
                )


@override_settings(STORAGES=TEST_STORAGES)
class WeekendPageAllChoicesTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#214, #284: nella pagina del weekend «Scelte di tutti» sulla riga di ogni
    sessione dal via e, a destra, il riepilogo del weekend; solo giocatori e
    manager. Niente più card «Risultati ufficiali»: i risultati stanno sulle righe."""

    def _get(self, weekend, query=""):
        return self.client.get(
            reverse("weekend_details", args=[self.championship.id, weekend.id]) + query
        )

    def test_before_the_start_no_buttons_and_the_summary_says_from_the_start(self):
        self.client.force_login(self.user)

        response = self._get(self.regular_weekend)

        self.assertIsNone(response.context["all_choices"]["summary_url"])
        self.assertNotContains(response, "Scelte di tutti")
        self.assertContains(response, "Riepilogo del weekend")
        self.assertContains(response, "dal via")
        self.assertNotContains(response, "Risultati ufficiali")

    def test_buttons_only_for_started_sessions(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id

        response = self._get(self.regular_weekend, "?from=play")

        qualifying_url = reverse(
            "race_qualifying_all_choices", args=[c, w, self.regular_qualifying.id]
        )
        self.assertContains(
            response,
            f'<a href="{qualifying_url}?from=play" class="btn-secondary shrink-0">'
            "Scelte di tutti</a>",
            html=True,
        )
        self.assertContains(response, "Scelte di tutti", count=1)
        self.assertContains(
            response,
            f'href="{reverse("weekend_all_choices", args=[c, w])}?from=play"',
        )
        gp_url = reverse("regular_race_all_choices", args=[c, w, self.regular_race.id])
        self.assertNotContains(response, gp_url)

    def test_sprint_weekend_without_the_sprint_qualifying_page_yet(self):
        # Le Qualifiche Sprint avranno la loro pagina con #207; i risultati
        # ci sono già (#197).
        past = timezone.now() - timedelta(days=1)
        self.sprint_weekend.sprint_qualifying_start = past
        self.sprint_weekend.sprint_start = past
        self.sprint_weekend.qualifying_start = past
        self.sprint_weekend.race_start = past
        self.sprint_weekend.save()
        self.client.force_login(self.user)

        response = self._get(self.sprint_weekend)

        urls = {s["label"]: s["all_choices_url"] for s in response.context["sessions"]}
        self.assertIsNone(urls["Qualifiche Sprint"])
        self.assertTrue(
            all(urls[label] for label in ("Sprint", "Qualifiche", "Gran Premio"))
        )
        self.assertContains(response, "Scelte di tutti", count=3)
        self.assertContains(response, ">Risultati</a>", count=4)
        self.assertNotContains(response, ">Rivedi</a>")

    def test_managers_who_do_not_play_see_them(self):
        manager = get_user_model().objects.create_user(
            username="gestore", email="gestore@example.com", password="pw123456!"
        )
        ChampionshipManager.objects.create(user=manager, championship=self.championship)
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(manager)

        response = self._get(self.regular_weekend)

        self.assertIsNotNone(response.context["all_choices"])
        self.assertContains(response, "Scelte di tutti", count=1)

    def test_outsiders_only_see_the_results(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.outsider)

        response = self._get(self.regular_weekend)

        self.assertIsNone(response.context["all_choices"])
        self.assertNotContains(response, "Scelte di tutti")
        self.assertNotContains(response, "Scelte dei giocatori")
        self.assertContains(response, ">Risultati</a>")


@override_settings(STORAGES=TEST_STORAGES)
class AllChoicesSessionBarTests(WeekendPagesFixture, TestCase):
    """#282: nelle pagine delle scelte di tutti la barra delle sessioni del
    weekend e, dal via, il pulsante «Risultati» della stessa sessione."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.c = self.championship.id

    def _start_sprint_weekend(self):
        past = timezone.now() - timedelta(days=1)
        self.sprint_weekend.sprint_qualifying_start = past
        self.sprint_weekend.sprint_start = past
        self.sprint_weekend.qualifying_start = past
        self.sprint_weekend.race_start = past
        self.sprint_weekend.save()

    def test_before_the_start_only_the_open_page_is_lit(self):
        w = self.regular_weekend.id
        url = reverse(
            "regular_race_all_choices", args=[self.c, w, self.regular_race.id]
        )

        response = self.client.get(url)

        bar = response.context["session_bar"]
        self.assertEqual(
            [item["label"] for item in bar], ["Qualifiche", "Gran Premio", "Riepilogo"]
        )
        self.assertEqual([item["active"] for item in bar], [False, True, False])
        self.assertTrue(all(item["url"] is None for item in bar))
        self.assertEqual(bar[0]["reason"], "Dal via")
        self.assertEqual(bar[2]["reason"], "Dal via")
        self.assertIsNone(response.context["results_url"])
        self.assertContains(response, 'aria-current="page">Gran Premio</span>')
        self.assertContains(response, 'aria-disabled="true" title="Dal via"', count=2)

    def test_sprint_weekend_links_keep_league_and_starting_page(self):
        self._start_sprint_weekend()
        w = self.sprint_weekend.id
        url = reverse("sprint_race_all_choices", args=[self.c, w, self.sprint_race.id])
        query = f"?league={self.league.id}&from=play"

        response = self.client.get(url + query)

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertEqual(
            list(bar),
            ["Qualifiche Sprint", "Sprint", "Qualifiche", "Gran Premio", "Riepilogo"],
        )
        # Le Qualifiche Sprint avranno la loro pagina con #207.
        self.assertIsNone(bar["Qualifiche Sprint"]["url"])
        self.assertEqual(bar["Qualifiche Sprint"]["reason"], "In arrivo")
        self.assertTrue(bar["Sprint"]["active"])
        qualifying_url = reverse(
            "race_qualifying_all_choices",
            args=[self.c, w, self.sprint_weekend_qualifying.id],
        )
        self.assertEqual(bar["Qualifiche"]["url"], qualifying_url + query)
        self.assertEqual(
            bar["Riepilogo"]["url"],
            reverse("weekend_all_choices", args=[self.c, w]) + query,
        )
        self.assertContains(
            response, f'href="{qualifying_url}?league={self.league.id}&amp;from=play"'
        )
        # I risultati non hanno il filtro per lega: resta solo la pagina di partenza.
        results_url = reverse(
            "sprint_race_results", args=[self.c, w, self.sprint_race.id]
        )
        self.assertEqual(response.context["results_url"], results_url + "?from=play")
        self.assertContains(response, f'href="{results_url}?from=play"')

    def test_results_button_on_the_qualifying_page_from_the_start(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        w = self.regular_weekend.id
        url = reverse(
            "race_qualifying_all_choices",
            args=[self.c, w, self.regular_qualifying.id],
        )

        response = self.client.get(url)

        results_url = reverse(
            "race_qualifying_results", args=[self.c, w, self.regular_qualifying.id]
        )
        self.assertContains(response, f'href="{results_url}"')
        self.assertContains(response, ">Risultati</a>")
        self.assertTrue(response.context["session_bar"][0]["active"])

    def test_summary_lights_riepilogo_and_links_the_sessions(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        w = self.regular_weekend.id

        response = self.client.get(reverse("weekend_all_choices", args=[self.c, w]))

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertTrue(bar["Riepilogo"]["active"])
        self.assertIsNone(response.context["results_url"])
        qualifying_url = reverse(
            "race_qualifying_all_choices",
            args=[self.c, w, self.regular_qualifying.id],
        )
        self.assertEqual(bar["Qualifiche"]["url"], qualifying_url)
        self.assertEqual(bar["Gran Premio"]["reason"], "Dal via")
        # Nel dettaglio il nome della sessione porta alla sua pagina, dal via.
        details = response.context["rows"][0]["sessions"]
        self.assertEqual(
            [(d["label"], d["url"]) for d in details],
            [("Qualifiche", qualifying_url), ("Gran Premio", None)],
        )
        self.assertContains(response, f'<a href="{qualifying_url}" class="label')

    def test_league_filter_and_sorting_keep_the_starting_page(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        w = self.regular_weekend.id
        url = reverse(
            "regular_race_all_choices", args=[self.c, w, self.regular_race.id]
        )

        response = self.client.get(url + "?from=play")

        for league_filter in response.context["league_filters"]:
            self.assertIn("from=play", league_filter["url"])
        for header in response.context["headers"].values():
            self.assertIn("from=play", header["url"])


@override_settings(STORAGES=TEST_STORAGES)
class SecondaryElementsColourTests(WeekendPagesFixture, TestCase):
    """#361: il rosso del tema resta a navigazione, marchio, errori e avvisi; link
    secondari, colonna ordinata e numeri informativi prendono il colore del testo.
    «Spendibili ora» resta verde anche a zero, per chi non può più scegliere."""

    SECONDARY_LINK = 'class="underline underline-offset-2 hover:text-accent"'

    def setUp(self):
        super().setUp()
        self.player = ChampionshipPlayer.objects.get(user=self.user)

    def test_spendable_now_stays_green_at_zero_for_who_cannot_choose(self):
        other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        self.player.available_credit = -20
        self.player.last_outbrake_race = other_race
        self.player.save(update_fields=["available_credit", "last_outbrake_race"])
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        self.assertContains(response, "Non puoi più scegliere le gare")
        self.assertContains(response, '<p class="stat-value text-ok">0</p>')

    def test_text_links_are_underlined_not_red(self):
        for name in ("game_faq", "terms", "privacy"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, self.SECONDARY_LINK)
                # Il logo «Fanta F1» resta rosso: niente link rossi
                self.assertNotRegex(
                    response.content.decode(), r'<a [^>]*class="text-accent"'
                )

    def test_login_and_register_cross_links(self):
        response = self.client.get(reverse("login"))
        self.assertContains(
            response,
            'class="font-semibold underline underline-offset-2 hover:text-accent">'
            "Registrati</a>",
        )
        self.assertNotContains(response, "text-accent hover:underline")

    def test_the_sorted_column_is_not_red(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)
        url = reverse(
            "regular_race_all_choices",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )

        response = self.client.get(f"{url}?sort=name")

        self.assertContains(response, 'class="hover:text-accent text-ink"')
        self.assertNotContains(response, 'class="hover:text-accent text-accent"')

    def test_tables_shade_the_picked_driver_row_instead_of_red_text(self):
        team = SimpleNamespace(short_name="Ferrari")
        results = [
            SimpleNamespace(
                driver_id=driver_id,
                driver=SimpleNamespace(first_name="Nome", last_name=name, team=team),
                position=position,
                position_delta=0,
                starting_grid=position,
                points=points,
            )
            for driver_id, name, position, points in (
                (1, "Primo", 1, 25),
                (2, "Scelto", 2, 18),
            )
        ]

        html = render_to_string(
            "fantaApp/_race_classification.html",
            {"results": results, "selected_driver_ids": [2]},
        )

        # P1 in the normal text colour, the picked driver on a shaded row
        self.assertNotIn("bg-accent-strong", html)
        self.assertIn('<tr class="row-selected">', html)
        self.assertEqual(html.count("row-selected"), 1)
        self.assertNotIn("text-accent", html)
        self.assertIn('<span class="badge-muted ml-1">Tuo</span>', html)

    def test_standings_shade_the_own_row(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_league_standings", args=[self.championship.id])
        )

        self.assertContains(response, 'class="row-me"', count=1)
        self.assertContains(response, '<span class="badge-muted ml-2">Tu</span>')
        self.assertNotContains(response, "badge-accent ml-2")


@override_settings(STORAGES=TEST_STORAGES)
class NextWeekendAllChoicesLinksTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#285, #360: in Prossimo weekend «Hanno scelto X/Y» è testo; ogni sessione
    ha un solo pulsante «Scelte di tutti» sulla destra, prima e dopo il via
    (dal via accanto a «Risultati», come nella pagina del weekend). Solo
    giocatori e manager."""

    def setUp(self):
        super().setUp()
        c, w = self.championship.id, self.regular_weekend.id
        self.url = reverse("championship_next_weekend", args=[c])
        self.qualifying_page = reverse(
            "race_qualifying_all_choices", args=[c, w, self.regular_qualifying.id]
        )
        self.gp_page = reverse(
            "regular_race_all_choices", args=[c, w, self.regular_race.id]
        )

    def _button(self, page):
        return (
            f'<a href="{page}?from=play" class="btn-secondary shrink-0">'
            "Scelte di tutti</a>"
        )

    def test_before_the_start_the_same_button_on_the_right(self):
        # Prima del via quella pagina mostra quanti hanno scelto, lega per lega.
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertContains(response, self._button(self.gp_page), html=True)
        self.assertContains(response, self._button(self.qualifying_page), html=True)
        self.assertContains(response, "Scelte di tutti", count=2)

    def test_the_count_is_plain_grey_text(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        html = response.content.decode()
        count = html[html.index("Hanno scelto:") - 200 : html.index("nel campionato")]
        self.assertIn('<p class="note mt-1">', count)
        self.assertNotIn("<a ", count)
        self.assertNotIn("text-accent", count)

    def test_from_the_start_the_button_next_to_the_results(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertContains(
            response,
            f'<a href="{self.qualifying_page}?from=play" class="btn-secondary shrink-0">'
            "Scelte di tutti</a>",
            html=True,
        )
        # Un pulsante per sessione: la qualifica partita e il GP ancora da correre
        self.assertContains(response, "Scelte di tutti", count=2)
        self.assertContains(response, self._button(self.gp_page), html=True)

    def test_the_sprint_qualifying_count_stays_plain(self):
        # Le Qualifiche Sprint avranno la loro pagina con #207. Weekend regular
        # già corso: il prossimo è quello sprint.
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(days=30)
        self.regular_weekend.race_start = timezone.now() - timedelta(days=29)
        self.regular_weekend.save()
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        sessions = response.context["next_weekend"]["all_sessions"]
        urls = {s["label"]: s["all_choices_url"] for s in sessions}
        self.assertIsNone(urls["Qualifiche Sprint"])
        self.assertTrue(urls["Sprint"])
        # Un pulsante per Sprint, qualifica e GP, nessuno per le Qualifiche Sprint
        self.assertContains(response, "Scelte di tutti", count=3)

    def test_managers_who_do_not_play_get_the_links(self):
        manager = get_user_model().objects.create_user(
            username="gestore", email="gestore@example.com", password="pw123456!"
        )
        ChampionshipManager.objects.create(user=manager, championship=self.championship)
        self.client.force_login(manager)

        response = self.client.get(self.url)

        self.assertContains(response, self._button(self.gp_page), html=True)

    def test_outsiders_get_no_links(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertNotContains(response, self.gp_page)


@override_settings(STORAGES=TEST_STORAGES)
class MyChoicesWeekendSummaryLinkTests(WeekendPagesFixture, TestCase):
    """#215: in Le mie scelte ogni weekend giocato e già iniziato ha il link al
    riepilogo del weekend di tutti i giocatori (#208)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        PlayerQualifyingChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.regular_qualifying,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
        )
        self.url = reverse("championship_my_choices", args=[self.championship.id])
        self.summary_url = reverse(
            "weekend_all_choices",
            args=[self.championship.id, self.regular_weekend.id],
        )

    def test_not_before_the_weekend_starts(self):
        response = self.client.get(self.url)

        self.assertContains(response, "GP Regular")  # il weekend giocato c'è
        self.assertNotContains(response, self.summary_url)

    def test_from_the_first_session(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.summary_url}"')
        self.assertContains(response, "Riepilogo del weekend")


@override_settings(STORAGES=TEST_STORAGES)
class CountryFlagsTests(WeekendPagesFixture, TestCase):
    """#132: la bandiera del paese del GP al posto del badge «R1…R24», col nome
    del paese in italiano; per un paese senza bandiera resta il badge."""

    # Circuit.country dei calendari 2025 e 2026, come li salva l'import.
    CALENDAR_COUNTRIES = [
        "Australia", "Austria", "Azerbaijan", "Bahrain", "Belgium", "Brazil",
        "Canada", "China", "Hungary", "Italy", "Japan", "Malaysia", "Mexico", "Monaco",
        "Netherlands", "Qatar", "Saudi Arabia", "Singapore", "Spain", "UAE",
        "UK", "USA",
    ]  # fmt: skip

    def _flag(self, weekend, size=""):
        return Template("{% load countries %}{% weekend_flag weekend size %}").render(
            Context({"weekend": weekend, "size": size})
        )

    def test_every_calendar_country_has_a_flag(self):
        for name in self.CALENDAR_COUNTRIES:
            code, italian = countries.country(name)
            self.assertIsNotNone(code, name)
            self.assertIsNotNone(finders.find(f"fantaApp/img/flags/{code}.svg"), name)
            self.assertNotEqual(italian, "", name)

    def test_flag_with_the_italian_name(self):
        html = self._flag(self.regular_weekend, "xl")

        self.assertIn('alt="Italia"', html)
        self.assertIn("fantaApp/img/flags/it.svg", html)
        self.assertNotIn("pos-badge", html)

    def test_unknown_country_keeps_the_round_badge(self):
        self.regular_weekend.circuit.country = "Atlantide"

        html = self._flag(self.regular_weekend)

        self.assertIn("pos-badge", html)
        self.assertIn("R1", html)
        self.assertNotIn("<img", html)

    def test_grand_prix_held_in_another_country(self):
        # #280: nel 2026 il GP del Bahrein si corre a Sepang, in Malesia.
        self.regular_weekend.event_name = "Bahrain Grand Prix in Malaysia"
        self.regular_weekend.circuit.country = "Malaysia"

        html = self._flag(self.regular_weekend)

        self.assertIn('alt="Bahrein"', html)
        self.assertIn("fantaApp/img/flags/bh.svg", html)
        self.assertEqual(countries.country_it("Malaysia"), "Malesia")

    def test_italian_country_names(self):
        self.assertEqual(countries.country_it("UK"), "Regno Unito")
        self.assertEqual(countries.country_it("USA"), "Stati Uniti")
        self.assertEqual(countries.country_it("Atlantide"), "Atlantide")

    def test_weekend_page(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                "weekend_details",
                args=[self.championship.id, self.regular_weekend.id],
            )
        )

        self.assertContains(response, 'alt="Italia"')
        self.assertContains(response, "Round 1 · Monza · Italia")


@override_settings(STORAGES=TEST_STORAGES)
class SelfHostedFontTests(TestCase):
    """#274: il font arriva dal nostro sito, nessuna pagina chiama Google Fonts
    (l'IP di chi visita non va a Google)."""

    def test_pages_do_not_call_google(self):
        response = self.client.get(reverse("game"))

        self.assertNotContains(response, "fonts.googleapis.com")
        self.assertNotContains(response, "fonts.gstatic.com")
        self.assertContains(response, "titillium-web-latin-400-normal.woff2")

    def test_server_error_page_neither(self):
        html = render_to_string("500.html")

        self.assertNotIn("fonts.googleapis.com", html)

    def test_every_font_in_the_css_exists(self):
        css_path = finders.find("fantaApp/css/main.css")
        with open(css_path, encoding="utf-8") as css:
            urls = re.findall(r"url\(\"?\.\./(fonts/[^)\"]+)", css.read())

        self.assertEqual(len(urls), 8)  # 4 pesi × latino e latino esteso
        for url in urls:
            self.assertIsNotNone(finders.find(f"fantaApp/{url}"), url)


@override_settings(STORAGES=TEST_STORAGES)
class ResultsSessionBarTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#283: nei risultati la barra delle sessioni del weekend, senza il
    riepilogo, per chiunque apra i risultati."""

    def setUp(self):
        super().setUp()
        self.c = self.championship.id

    def _start_sprint_weekend(self):
        past = timezone.now() - timedelta(days=1)
        self.sprint_weekend.sprint_qualifying_start = past
        self.sprint_weekend.sprint_start = past
        self.sprint_weekend.qualifying_start = past
        self.sprint_weekend.race_start = past
        self.sprint_weekend.save()

    def test_grand_prix_results_in_a_sprint_weekend(self):
        self._start_sprint_weekend()
        self.client.force_login(self.user)
        w = self.sprint_weekend.id
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")

        response = self.client.get(
            reverse("regular_race_results", args=[self.c, w, gp.id]) + "?from=play"
        )

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertEqual(
            list(bar), ["Qualifiche Sprint", "Sprint", "Qualifiche", "Gran Premio"]
        )
        # Le Qualifiche Sprint hanno i loro risultati (#197).
        self.assertEqual(
            bar["Qualifiche Sprint"]["url"],
            reverse(
                "sprint_race_qualifying_results",
                args=[self.c, w, self.sprint_qualifying.id],
            )
            + "?from=play",
        )
        self.assertEqual(
            bar["Sprint"]["url"],
            reverse("sprint_race_results", args=[self.c, w, self.sprint_race.id])
            + "?from=play",
        )
        self.assertEqual(
            bar["Qualifiche"]["url"],
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.sprint_weekend_qualifying.id],
            )
            + "?from=play",
        )
        self.assertTrue(bar["Gran Premio"]["active"])
        self.assertContains(response, 'aria-current="page">Gran Premio</span>')

    def test_qualifying_results_before_the_race(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)
        w = self.regular_weekend.id

        response = self.client.get(
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.regular_qualifying.id],
            )
        )

        bar = response.context["session_bar"]
        self.assertEqual(
            [(item["label"], item["active"]) for item in bar],
            [("Qualifiche", True), ("Gran Premio", False)],
        )
        self.assertEqual(bar[1]["reason"], "Dal via")
        self.assertContains(response, 'aria-disabled="true" title="Dal via"')

    def test_results_links_do_not_carry_the_league(self):
        # La lega è un filtro delle scelte di tutti: i risultati non lo usano.
        self._start_sprint_weekend()
        self.client.force_login(self.user)
        w = self.sprint_weekend.id
        url = reverse("sprint_race_results", args=[self.c, w, self.sprint_race.id])

        response = self.client.get(url + f"?league={self.league.id}")

        bar = {item["label"]: item for item in response.context["session_bar"]}
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        self.assertEqual(
            bar["Gran Premio"]["url"],
            reverse("regular_race_results", args=[self.c, w, gp.id]),
        )

    def test_outsiders_see_the_bar_too(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(days=1)
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.outsider)
        w = self.regular_weekend.id

        response = self.client.get(
            reverse("regular_race_results", args=[self.c, w, self.regular_race.id])
        )

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertEqual(
            bar["Qualifiche"]["url"],
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.regular_qualifying.id],
            ),
        )
        self.assertIsNone(response.context["all_choices_url"])


@override_settings(STORAGES=TEST_STORAGES)
class ResultsAllChoicesButtonTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#209, #210, #211, #212: dai risultati di GP, Sprint e qualifiche il
    pulsante «Scelte di tutti» porta a #203, #204 e #205/#206, solo per
    giocatori e manager del campionato."""

    def setUp(self):
        super().setUp()
        c = self.championship.id
        self.results_url = reverse(
            "regular_race_results",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.all_choices_url = reverse(
            "regular_race_all_choices",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )

    def test_players_see_the_button(self):
        self.client.force_login(self.user)

        response = self.client.get(self.results_url)

        self.assertContains(response, f'href="{self.all_choices_url}"')
        self.assertContains(response, "Scelte di tutti")

    def test_outsiders_do_not(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.results_url)

        self.assertNotContains(response, "Scelte di tutti")

    def test_sprint_results_link_to_the_sprint_choices(self):
        self.client.force_login(self.user)
        args = [self.championship.id, self.sprint_weekend.id, self.sprint_race.id]

        response = self.client.get(reverse("sprint_race_results", args=args))

        self.assertContains(
            response, f'href="{reverse("sprint_race_all_choices", args=args)}"'
        )

    def test_saturday_qualifying_results_link_to_its_choices(self):
        self.client.force_login(self.user)
        args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(
            response,
            f'href="{reverse("race_qualifying_all_choices", args=args)}"',
        )

    def test_sprint_weekend_qualifying_results_link_to_its_choices(self):
        # Pagina aperta dal via, ancora senza classifica.
        self.sprint_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()
        self.client.force_login(self.user)
        args = [
            self.championship.id,
            self.sprint_weekend.id,
            self.sprint_weekend_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(
            response,
            f'href="{reverse("race_qualifying_all_choices", args=args)}"',
        )

    def test_outsiders_do_not_on_the_qualifying_results(self):
        self.client.force_login(self.outsider)
        args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(response, "1:21.123")  # la classifica la vedono
        self.assertNotContains(response, "Scelte di tutti")


@override_settings(STORAGES=TEST_STORAGES)
class GrandPrixResultsStartingGridTests(WeekendPagesFixture, TestCase):
    """#233: nei risultati del GP la griglia di partenza in sola lettura, in una
    seconda scheda con i risultati, da sola durante la gara."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_results",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )
        self.pupillo = Driver.objects.get(api_id="drv-smoke-2")
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.regular_race,
            driver=self.pupillo,
            spent_amount=50,
            is_pupillo=True,
        )

    def test_with_results_the_grid_is_the_second_tab(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'role="tablist"')
        self.assertContains(response, 'href="#arrivo"')
        self.assertContains(response, 'href="#griglia"')
        self.assertEqual(
            [o["grid_position"] for o in response.context["start_grid"]], [1, 2]
        )

    def test_the_grid_is_read_only_and_shows_the_picks(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, "data-select-driver")
        self.assertContains(response, " is-selected", count=1)
        self.assertContains(
            response, '<span class="grid-pupillo is-pupillo">★ Pupillo</span>'
        )

    def test_during_the_race_only_the_grid_is_shown(self):
        self.regular_race.entries.all().delete()
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, 'class="start-grid"')
        self.assertNotContains(response, 'role="tablist"')


@override_settings(STORAGES=TEST_STORAGES)
class SprintResultsStartingGridTests(WeekendPagesFixture, TestCase):
    """#234: come il GP (#233), con il solo costo e senza pupillo."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_results",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.sprint_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=30,
        )

    def test_with_results_the_grid_is_the_second_tab(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'href="#griglia"')
        self.assertEqual(
            [o["grid_position"] for o in response.context["start_grid"]], [1, 2]
        )
        self.assertContains(response, " is-selected", count=1)
        self.assertNotContains(response, "Classifica <strong>")
        self.assertNotContains(response, "grid-pupillo")

    def test_during_the_sprint_only_the_grid_is_shown(self):
        self.sprint_race.entries.all().delete()
        self.sprint_weekend.sprint_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, 'class="start-grid"')
        self.assertNotContains(response, 'role="tablist"')


@override_settings(STORAGES=TEST_STORAGES)
class SprintResultsStateTests(WeekendPagesFixture, TestCase):
    """#192: come il GP (#191), ma la Sprint resta «in corso» per 2 ore."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_results",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.sprint_race,
            driver=Driver.objects.get(api_id="drv-smoke-2"),
            spent_amount=60,
        )

    def _sprint_started(self, ago, *, with_results=False):
        self.sprint_weekend.sprint_start = timezone.now() - ago
        self.sprint_weekend.save()
        if not with_results:
            self.sprint_race.entries.all().delete()

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.sprint_race.entries.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse(
                "weekend_details", args=[self.championship.id, self.sprint_weekend.id]
            ),
            fetch_redirect_response=False,
        )

    def test_during_the_sprint_shows_the_choice_and_race_in_progress(self):
        self._sprint_started(timedelta(hours=1, minutes=59))

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, "Smoke2")
        self.assertNotContains(response, "Punti guadagnati")

    def test_after_two_hours_without_results_says_not_published(self):
        self._sprint_started(timedelta(hours=2, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")
        self.assertNotContains(response, "Gara in corso")

    def test_with_results_shows_the_classification(self):
        self._sprint_started(timedelta(hours=1), with_results=True)

        response = self.client.get(self.url)

        self.assertEqual(response.context["session_state"], "results")
        self.assertContains(response, "Punti guadagnati")


@override_settings(STORAGES=TEST_STORAGES)
class WeekendDetailSessionsTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#61: pagina del weekend con orario, stato della scelta e un solo pulsante
    per sessione, secondo lo stato, come Prossimo weekend (#193)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        rw, sw = self.regular_weekend.id, self.sprint_weekend.id
        self.url = reverse("weekend_details", args=[c, rw])
        self.sprint_url = reverse("weekend_details", args=[c, sw])
        self.race_choice_url = reverse(
            "regular_race_choice", args=[c, rw, self.regular_race.id]
        )
        self.qualifying_choice_url = reverse(
            "race_qualifying_choice", args=[c, rw, self.regular_qualifying.id]
        )
        self.qualifying_results_url = reverse(
            "race_qualifying_results", args=[c, rw, self.regular_qualifying.id]
        )

    def _start_qualifying(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

    def test_open_sessions_lead_to_the_choice(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.race_choice_url}"')
        self.assertContains(response, "Da scegliere")

    def test_a_saved_choice_can_be_changed(self):
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=10,
        )

        response = self.client.get(self.url)

        self.assertContains(response, "✓ Scelta effettuata")
        self.assertContains(response, "Modifica")

    def test_without_the_grid_the_choice_is_switched_off(self):
        self.regular_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.race_choice_url}"')
        self.assertContains(response, "griglia non ancora disponibile")
        self.assertContains(response, 'aria-disabled="true"')

    def test_started_sessions_lead_to_the_results(self):
        self._start_qualifying()

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')
        self.assertNotContains(response, f'href="{self.qualifying_choice_url}"')
        self.assertContains(response, "Scelte chiuse")
        # Il GP del weekend è ancora da scegliere.
        self.assertContains(response, f'href="{self.race_choice_url}"')

    def test_non_players_see_the_results_but_not_the_choices(self):
        self._start_qualifying()
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')
        self.assertNotContains(response, "Scegli")
        self.assertNotContains(response, "Scelte chiuse")

    def test_links_keep_the_way_back_to_next_weekend(self):
        self._start_qualifying()

        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(response, f'href="{self.qualifying_results_url}?from=play"')
        self.assertContains(response, f'href="{self.race_choice_url}?from=play"')

    def test_queries_do_not_grow_with_the_sessions(self):
        # Il weekend regular ha 2 sessioni, quello sprint 4.
        with CaptureQueriesContext(connection) as regular:
            self.client.get(self.url)
        with CaptureQueriesContext(connection) as sprint:
            self.client.get(self.sprint_url)

        self.assertEqual(len(regular.captured_queries), len(sprint.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class DynamicTextsTests(WeekendPagesFixture, TestCase):
    """#101: i testi con un numero si scrivono per intero al singolare e al
    plurale, verificati con 0, 1 e 2 o più elementi."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.drivers = list(Driver.objects.filter(api_id__startswith="drv-smoke"))

    def _other_player(self, championship, username="secondo"):
        user = get_user_model().objects.create_user(
            username=username, email=f"{username}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=championship,
            league=championship.leagues.first(),
            player_name=username,
        )

    def _choose_all_but_the_sprint_weekend_gp(self):
        d1, d2 = self.drivers
        for driver in (d1, d2):
            PlayerRaceChoice.objects.create(
                player=self.player,
                race=self.regular_race,
                driver=driver,
                spent_amount=10,
            )
        PlayerQualifyingChoice.objects.create(
            player=self.player, qualifying=self.regular_qualifying, driver=d1
        )
        PlayerSprintQualifyingChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_qualifying,
            driver=d1,
            selection_slot="sq1",
        )
        PlayerRaceChoice.objects.create(
            player=self.player, race=self.sprint_race, driver=d1, spent_amount=10
        )
        PlayerQualifyingMultiChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_weekend_qualifying,
            driver=d1,
            selection_slot="q1_pass",
        )

    def test_next_weekend_choices_to_make(self):
        url = reverse("championship_next_weekend", args=[self.championship.id])

        page = self.client.get(url)
        self.assertContains(page, "2 scelte da fare")
        self.assertContains(page, "6 scelte aperte in tutto")

        PlayerQualifyingChoice.objects.create(
            player=self.player,
            qualifying=self.regular_qualifying,
            driver=self.drivers[0],
        )
        page = self.client.get(url)
        self.assertContains(page, "1 scelta da fare")
        self.assertContains(page, "5 scelte aperte in tutto")

    def test_one_choice_left_in_the_other_weekends(self):
        self._choose_all_but_the_sprint_weekend_gp()

        page = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        self.assertContains(page, "1 scelta aperta in tutto")
        self.assertNotContains(page, "scelte da fare")

    def test_players_in_the_standings(self):
        url = reverse("championship_general_standings", args=[self.championship.id])

        self.assertContains(self.client.get(url), "1 giocatore<")
        self._other_player(self.championship)
        self.assertContains(self.client.get(url), "2 giocatori<")

    def test_players_on_the_join_page(self):
        url = reverse("join_championship", args=[self.open_championship.id])

        self.assertContains(self.client.get(url), "0 giocatori")
        self._other_player(self.open_championship)
        page = self.client.get(url)
        self.assertContains(page, "1 giocatore")
        self.assertNotContains(page, "1 giocatori")
        self.assertContains(page, "Iscrizione al campionato")

    def test_weekends_not_played(self):
        past = timezone.now() - timedelta(days=1)
        for weekend in (self.regular_weekend, self.sprint_weekend):
            for field in (
                "sprint_qualifying_start",
                "sprint_start",
                "qualifying_start",
                "race_start",
            ):
                if getattr(weekend, field):
                    setattr(weekend, field, past)
            weekend.save()
        url = reverse("championship_my_choices", args=[self.championship.id])

        self.assertContains(self.client.get(url), "2 weekend non giocati")
        PlayerRaceChoice.objects.create(
            player=self.player,
            race=self.regular_race,
            driver=self.drivers[0],
            spent_amount=10,
        )
        self.assertContains(self.client.get(url), "1 weekend non giocato")

    def test_season_legend_races(self):
        def description(term, total, remaining):
            legend = dashboard._season_standings_legend(total, remaining)
            return next(item["description"] for item in legend if item["term"] == term)

        self.assertIn("le 2 gare ancora", description("Budget/gara", 24, 2))
        self.assertIn("l'unica gara ancora", description("Budget/gara", 24, 1))
        self.assertIn("Non disponibile", description("Budget/gara", 24, 0))
        self.assertIn("alle 24 gare", description("Proiezione", 24, 0))
        self.assertIn("all'unica gara", description("Proiezione", 1, 0))

    def test_pupillo_streak(self):
        def title(streak):
            option = SimpleNamespace(
                driver=self.drivers[0],
                previous_pupillo_streak=streak,
                over_budget=False,
                grid_position=1,
                cost=10,
            )
            return render_to_string(
                "fantaApp/_start_grid.html",
                {"driver_options": [option], "with_pupillo": True},
            )

        self.assertIn('title="Pupillo nella gara precedente"', title(1))
        self.assertIn('title="Pupillo da 3 gare consecutive"', title(3))
        self.assertNotIn('title="Pupillo', title(0))

    def test_my_choices_slot_names_in_italian(self):
        self._choose_all_but_the_sprint_weekend_gp()

        page = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        # #381: the Sprint qualifying turns by their positions
        self.assertContains(page, "P17 o oltre")
        self.assertNotContains(page, "eliminato")
        self.assertContains(page, "Passano il Q1")
        self.assertNotContains(page, "Out in SQ1")
        self.assertNotContains(page, "Pass Q1")


@override_settings(STORAGES=TEST_STORAGES)
class ManagerPendingPicksTests(WeekendPagesFixture, TestCase):
    """#71: in Gestione → Giocatori il manager vede chi deve ancora fare le
    scelte del prossimo weekend, sessione per sessione."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)  # manager e giocatore nel fixture
        self.url = reverse("championship_manage_players", args=[self.championship.id])
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.driver = Driver.objects.get(api_id="drv-smoke-1")

    def _player(self, username):
        user = get_user_model().objects.create_user(
            username=username, email=f"{username}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=self.championship,
            league=self.league,
            player_name=username,
        )

    def _choose_gp(self, player):
        PlayerRaceChoice.objects.create(
            player=player, race=self.regular_race, driver=self.driver, spent_amount=10
        )

    def _choose_qualifying(self, player):
        PlayerQualifyingChoice.objects.create(
            player=player, qualifying=self.regular_qualifying, driver=self.driver
        )

    def _rows(self, response):
        return {
            row["player"].player_name: row["cells"]
            for row in response.context["board"]["rows"]
        }

    def test_shows_who_still_has_to_choose(self):
        self._choose_gp(self._player("secondo"))

        response = self.client.get(self.url)

        board = response.context["board"]
        self.assertEqual(board["weekend"], self.regular_weekend)
        self.assertEqual(
            [s["label"] for s in board["sessions"]], ["Qualifiche", "Gran Premio"]
        )
        self.assertEqual(
            self._rows(response),
            {"Giocatore": [False, False], "secondo": [False, True]},
        )
        self.assertContains(response, "2 giocatori devono ancora scegliere")

    def test_who_has_chosen_everything_goes_last(self):
        done = self._player("aaa")
        self._choose_gp(done)
        self._choose_qualifying(done)

        response = self.client.get(self.url)

        names = [row["player"].player_name for row in response.context["board"]["rows"]]
        self.assertEqual(names, ["Giocatore", "aaa"])
        self.assertContains(response, "1 giocatore deve ancora scegliere")

    def test_everyone_up_to_date(self):
        self._choose_gp(self.player)
        self._choose_qualifying(self.player)

        response = self.client.get(self.url)

        self.assertContains(response, "Tutti in pari")

    def test_started_sessions_are_left_out(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self.url)

        self.assertEqual(
            [s["label"] for s in response.context["board"]["sessions"]],
            ["Gran Premio"],
        )

    def test_a_race_without_grid_is_marked(self):
        self.regular_race.starting_grid.all().delete()

        self.assertContains(self.client.get(self.url), "senza griglia")

    def test_queries_do_not_grow_with_the_players(self):
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.url)
        for n in range(3):
            self._choose_gp(self._player(f"extra{n}"))
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


@override_settings(STORAGES=TEST_STORAGES)
class UserDashboardTests(TestCase):
    """#62: i campionati gestiti li prepara la view, senza schede doppie e con un
    numero di query che non cresce con i campionati."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="manager", email="manager@example.com", password="password123"
        )
        self.client.force_login(self.user)

    def _championship(self, name, *, plays, manages, leagues=1, others=0, active=True):
        championship = Championship.objects.create(name=name, year=2026, active=active)
        league_objs = [
            League.objects.create(championship=championship, name=f"Lega {n}")
            for n in range(leagues)
        ]
        if plays:
            ChampionshipPlayer.objects.create(
                user=self.user,
                championship=championship,
                league=league_objs[0],
                player_name="Io",
            )
        if manages:
            ChampionshipManager.objects.create(
                user=self.user, championship=championship
            )
        for n in range(others):
            other = get_user_model().objects.create_user(
                username=f"{name}-g{n}",
                email=f"{name}-g{n}@example.com",
                password="password123",
            )
            ChampionshipPlayer.objects.create(
                user=other,
                championship=championship,
                league=league_objs[n % leagues],
                player_name=f"Giocatore {n}",
            )
        return championship

    def test_played_and_managed_championship_is_one_card_with_the_badge(self):
        self._championship("Doppio", plays=True, manages=True)
        self._championship("Solo gioco", plays=True, manages=False)
        managed_only = self._championship("Solo gestione", plays=False, manages=True)

        response = self.client.get(reverse("user_dashboard"))

        self.assertContains(response, "Doppio", count=1)
        badges = {
            e.championship.name: e.is_manager for e in response.context["championship"]
        }
        self.assertEqual(badges, {"Doppio": True, "Solo gioco": False})
        self.assertEqual(
            list(response.context["managed_championships"]), [managed_only]
        )

    def test_managed_cards_count_leagues_and_players_in_full_words(self):
        self._championship("Una lega", plays=False, manages=True, leagues=1, others=1)
        self._championship("Due leghe", plays=False, manages=True, leagues=2, others=3)

        response = self.client.get(reverse("user_dashboard"))

        html = " ".join(response.content.decode().split())
        self.assertIn('<strong class="text-ink">1</strong> lega', html)
        self.assertIn('<strong class="text-ink">1</strong> giocatore', html)
        self.assertIn('<strong class="text-ink">2</strong> leghe', html)
        self.assertIn('<strong class="text-ink">3</strong> giocatori', html)
        self.assertNotIn("legha", html)

    def test_number_of_queries_does_not_grow_with_the_championships(self):
        self._championship("A", plays=True, manages=True)
        self._championship("B", plays=False, manages=True, others=1)
        with CaptureQueriesContext(connection) as few:
            self.client.get(reverse("user_dashboard"))

        for n in range(4):
            self._championship(f"Gioco {n}", plays=True, manages=n % 2 == 0)
            self._championship(f"Gestione {n}", plays=False, manages=True, others=2)
        with CaptureQueriesContext(connection) as many:
            self.client.get(reverse("user_dashboard"))

        self.assertEqual(len(many), len(few))


@override_settings(STORAGES=TEST_STORAGES)
class ErrorPagesTests(TestCase):
    """#68: pagine d'errore con lo stile del sito. Nei test DEBUG è False, come
    in produzione, quindi Django usa 404.html e 500.html."""

    def test_unknown_address_shows_the_404_page(self):
        response = self.client.get("/pagina-che-non-esiste/")

        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, "Pagina non trovata", status_code=404)
        self.assertContains(response, f'href="{reverse("home")}"', status_code=404)
        self.assertNotContains(response, "I miei campionati", status_code=404)

    def test_logged_in_users_can_go_back_to_their_championships(self):
        user = get_user_model().objects.create_user(
            username="perso", email="perso@example.com", password="pw123456!"
        )
        self.client.force_login(user)

        # Anche i 404 delle view (get_object_or_404) usano la stessa pagina.
        response = self.client.get(reverse("championship_dashboard", args=[999]))

        self.assertContains(response, "Pagina non trovata", status_code=404)
        self.assertContains(
            response, f'href="{reverse("user_dashboard")}"', status_code=404
        )

    def test_server_error_shows_the_500_page(self):
        self.client.raise_request_exception = False

        with patch("fantaApp.views.site.home.render", side_effect=RuntimeError):
            response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "Qualcosa è andato storto", status_code=500)
        self.assertContains(response, 'href="/"', status_code=500)


class TeamNameContrastTests(TestCase):
    """#293: in the light theme every team name in the driver picker reads at
    4.5:1 on its tinted panel, also at 18 px on phones. Same formulas as the CSS
    in frontend/input.css: panel = color-mix(team 8%, white), name =
    color-mix(team --team-name-mix, black), both interpolated in sRGB."""

    PANEL_TINT = 0.08
    DEFAULT_NAME_MIX = 0.82

    @staticmethod
    def _luminance(rgb):
        channels = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in (value / 255 for value in rgb)
        ]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    @staticmethod
    def _mix(color, other, share):
        return [c * share + o * (1 - share) for c, o in zip(color, other)]

    def test_every_team_name_reaches_4_5_to_1_in_the_light_theme(self):
        css = (django_settings.BASE_DIR / "frontend" / "input.css").read_text(
            encoding="utf-8"
        )
        teams = dict(
            re.findall(r"\.(team-[a-z]+)\s*\{\s*--team:\s*#([0-9a-f]{6});", css)
        )
        mixes = {}
        for selectors, percent in re.findall(
            r"([^{}]+)\{\s*--team-name-mix:\s*(\d+)%;", css
        ):
            for selector in re.findall(r"\.(team-[a-z]+)", selectors):
                mixes[selector] = int(percent) / 100
        self.assertGreaterEqual(len(teams), 11)

        for team, hex_color in teams.items():
            with self.subTest(team=team):
                color = [int(hex_color[i : i + 2], 16) for i in (0, 2, 4)]
                panel = self._mix(color, [255, 255, 255], self.PANEL_TINT)
                name = self._mix(
                    color, [0, 0, 0], mixes.get(team, self.DEFAULT_NAME_MIX)
                )
                lighter, darker = sorted(
                    (self._luminance(panel), self._luminance(name)), reverse=True
                )
                self.assertGreaterEqual((lighter + 0.05) / (darker + 0.05), 4.5)


@override_settings(STORAGES=TEST_STORAGES)
class ShareMetaTests(WeekendPagesFixture, TestCase):
    """Anteprima dei link nelle chat (#295): le pagine pubbliche hanno titolo,
    descrizione e immagine Open Graph, con indirizzi completi."""

    GENERIC_DESCRIPTION = "Sfida i tuoi amici: scegli i piloti a ogni weekend di gara"

    @staticmethod
    def _meta(html, attribute, name):
        match = re.search(rf'<meta {attribute}="{name}" content="([^"]*)"', html)
        return match and match.group(1)

    def _public_urls(self):
        urls = {name: reverse(name) for name in PageSmokeTests.PUBLIC_PAGES}
        for name, args in PageSmokeTests.PUBLIC_PAGES_WITH_ARGS.items():
            urls[name] = reverse(name, args=args)
        return urls

    def test_public_pages_have_their_own_description_and_open_graph(self):
        for name, url in self._public_urls().items():
            with self.subTest(route=name):
                html = self.client.get(url).content.decode()
                description = self._meta(html, "name", "description")

                self.assertTrue(description)
                self.assertNotIn(self.GENERIC_DESCRIPTION, description)
                self.assertEqual(
                    self._meta(html, "property", "og:description"), description
                )
                self.assertTrue(self._meta(html, "property", "og:title"))
                self.assertEqual(
                    self._meta(html, "property", "og:url"), f"http://testserver{url}"
                )
                self.assertEqual(
                    self._meta(html, "property", "og:image"),
                    "http://testserver/static/fantaApp/img/share-preview.jpg",
                )
                self.assertEqual(
                    self._meta(html, "name", "twitter:card"), "summary_large_image"
                )

    def test_preview_image_exists(self):
        self.assertTrue(finders.find("fantaApp/img/share-preview.jpg"))

    def test_other_pages_fall_back_to_the_generic_description(self):
        self.client.force_login(self.user)

        html = self.client.get(reverse("user_dashboard")).content.decode()

        self.assertIn(self.GENERIC_DESCRIPTION, self._meta(html, "name", "description"))
        self.assertEqual(self._meta(html, "property", "og:locale"), "it_IT")

    def test_race_results_preview_names_the_weekend(self):
        weekend = Weekend.objects.get(season=2026, round_number=1)

        html = self.client.get(
            reverse("f1_race_results", args=[2026, 1])
        ).content.decode()

        self.assertIn(weekend.event_name, self._meta(html, "property", "og:title"))
        self.assertIn(weekend.event_name, self._meta(html, "name", "description"))

    def test_invite_link_opened_without_login_previews_the_invite(self):
        invite_url = reverse("invite_accept", args=["token-di-prova"])

        response = self.client.get(invite_url, follow=True)
        html = response.content.decode()

        self.assertIn("invitato", self._meta(html, "property", "og:title"))

    def test_og_url_leaves_out_the_query_string(self):
        html = self.client.get(
            reverse("login") + "?next=/championships/&from=https://example.com"
        ).content.decode()

        self.assertEqual(
            self._meta(html, "property", "og:url"),
            f"http://testserver{reverse('login')}",
        )

    def test_plain_login_page_keeps_its_own_preview(self):
        html = self.client.get(reverse("login")).content.decode()

        self.assertEqual(self._meta(html, "property", "og:title"), "Accedi — Fanta F1")


@override_settings(STORAGES=TEST_STORAGES)
class SiteIconsTests(TestCase):
    """Icone del sito (#296): favicon dalla radice, icona per la schermata Home di
    iPhone e Android, colore della barra del browser."""

    @staticmethod
    def _png_size(path):
        with open(finders.find(path), "rb") as png:
            header = png.read(24)
        return int.from_bytes(header[16:20], "big"), int.from_bytes(
            header[20:24], "big"
        )

    def test_favicon_ico_at_the_root_redirects_to_the_static_file(self):
        response = self.client.get("/favicon.ico")

        self.assertRedirects(
            response,
            "/static/fantaApp/img/favicon.ico",
            status_code=302,
            fetch_redirect_response=False,
        )
        self.assertTrue(finders.find("fantaApp/img/favicon.ico"))

    def test_pages_link_the_icons_and_the_manifest(self):
        html = self.client.get(reverse("home")).content.decode()

        self.assertIn(
            '<link rel="apple-touch-icon" href="/static/fantaApp/img/apple-touch-icon.png" />',
            html,
        )
        self.assertIn('href="/static/fantaApp/img/favicon.ico" sizes="32x32"', html)
        self.assertIn(
            '<link rel="manifest" href="/static/fantaApp/site.webmanifest" />', html
        )

    def test_theme_color_follows_light_and_dark_theme(self):
        html = self.client.get(reverse("home")).content.decode()

        self.assertIn(
            '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#f9fafb"',
            html,
        )
        self.assertIn(
            '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#1a1b21"',
            html,
        )

    def test_light_theme_has_no_bright_white_surfaces(self):
        """#362: cards and the top menu on an off-white with a light shadow."""
        html = self.client.get(reverse("home")).content.decode()
        with open(finders.find("fantaApp/css/main.css"), encoding="utf-8") as f:
            css = f.read()

        self.assertIn('<header class="site-header ', html)
        self.assertIn("--bg-surface:#f9fafb", css)
        self.assertNotIn("--bg-surface:#fff", css)
        self.assertIn(".site-header{box-shadow:var(--shadow-surface)}", css)
        self.assertIn("box-shadow:var(--shadow-surface)", css.split(".card,")[1][:200])

    def test_icons_have_the_expected_sizes(self):
        self.assertEqual(
            self._png_size("fantaApp/img/apple-touch-icon.png"), (180, 180)
        )
        self.assertEqual(self._png_size("fantaApp/img/icon-192.png"), (192, 192))
        self.assertEqual(self._png_size("fantaApp/img/icon-512.png"), (512, 512))

    def test_manifest_points_to_existing_icons(self):
        with open(finders.find("fantaApp/site.webmanifest"), encoding="utf-8") as f:
            manifest = json.load(f)

        self.assertEqual(manifest["start_url"], "/")
        for icon in manifest["icons"]:
            with self.subTest(icon=icon["src"]):
                self.assertTrue(finders.find(f"fantaApp/{icon['src']}"))
                width, height = (int(n) for n in icon["sizes"].split("x"))
                self.assertEqual(
                    self._png_size(f"fantaApp/{icon['src']}"), (width, height)
                )


class MissedRegularQualifyingChoicePenaltyTests(TestCase):
    """Penalties for a missed regular qualifying choice (D.1.a.2, #153)."""

    def setUp(self):
        self.circuit = Circuit.objects.create(
            name="Imola", country="Italy", location="Imola", api_id="c-imo"
        )
        self.team = Team.objects.create(
            name="Quali Team", short_name="QPT", api_id="t-qpt", nationality="IT"
        )
        self.drivers = [
            Driver.objects.create(
                first_name=f"Qp{number}",
                last_name="Driver",
                number=80 + number,
                short_name=f"QP{number}",
                team=self.team,
                season=2026,
                api_id=f"qp-drv-{number}",
            )
            for number in (1, 2, 3)
        ]
        self.qualifyings = [self._create_qualifying(r) for r in (1, 2, 3, 4, 5)]

        championship = Championship.objects.create(name="Quali Cup", year=2026)
        league = League.objects.create(championship=championship, name="L")
        self.chooser, self.missing = [
            ChampionshipPlayer.objects.create(
                user=get_user_model().objects.create_user(
                    username=name, email=f"{name}@example.com", password="pw"
                ),
                championship=championship,
                league=league,
                player_name=name,
            )
            for name in ("chooser", "missing")
        ]

    def _create_qualifying(self, round_number, weekend_type="regular"):
        weekend = Weekend.objects.create(
            circuit=self.circuit,
            event_name=f"Quali GP {round_number}",
            round_number=round_number,
            season=2026,
            weekend_type=weekend_type,
            qualifying_start=timezone.now() - timedelta(days=1),
        )
        Race.objects.create(weekend=weekend, type="regular")
        qualifying = Qualifying.objects.create(weekend=weekend, type="regular")
        # Classification: QP1 P1, QP2 P2, QP3 P3
        for position, driver in enumerate(self.drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=qualifying, driver=driver, position=position
            )
        return qualifying

    def _apply(self, qualifying):
        return pc.apply_missed_qualifying_penalties(qualifying=qualifying)

    def _penalty(self, qualifying):
        return PlayerQualifyingPenalty.objects.get(
            player=self.missing, qualifying=qualifying
        )

    def test_first_and_second_missed_choice_only_malus(self):
        for qualifying in self.qualifyings[:2]:
            PlayerQualifyingChoice.objects.create(
                player=self.chooser, qualifying=qualifying, driver=self.drivers[0]
            )
            self._apply(qualifying)
            self.assertIsNone(self._penalty(qualifying).burned_driver)

            # Malus charged on its own, not on the Grand Prix cost
            self.assertEqual(self._penalty(qualifying).credit_charged, 30)
            bonus = bonuses.get_race_bonus(
                player=self.missing, race=qualifying.weekend.races.get()
            )
            self.assertEqual(bonus["credit_change"], 0)
            self.assertEqual(bonus["penalty_credit"], 30)
            self.assertEqual(bonus["points_multiplier"], 1)
            self.assertTrue(bonus["missed"])

        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, 2000 - 60)

        # Who chose is not penalized
        self.assertFalse(
            PlayerQualifyingPenalty.objects.filter(player=self.chooser).exists()
        )

    def test_third_missed_choice_burns_best_available_driver(self):
        # QP1 already used by missing in round 1, then rounds 2, 3 and 4 missed
        PlayerQualifyingChoice.objects.create(
            player=self.missing, qualifying=self.qualifyings[0], driver=self.drivers[0]
        )
        for qualifying in self.qualifyings[1:4]:
            self._apply(qualifying)
        self._apply(self.qualifyings[3])  # running again changes nothing

        self.assertIsNone(self._penalty(self.qualifyings[2]).burned_driver)
        third = self._penalty(self.qualifyings[3])
        self.assertEqual(third.burned_driver, self.drivers[1])
        bonus = bonuses.get_race_bonus(
            player=self.missing, race=self.qualifyings[3].weekend.races.get()
        )
        self.assertEqual(bonus["credit_change"], 0)
        self.assertIsNone(bonus["driver"])
        # Three penalties, the run repeated on round 4 charges nothing more
        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, 2000 - 90)

        # The burned driver can no longer be chosen
        with self.assertRaises(ValidationError):
            pc.choose_regular_quali_driver(
                player=self.missing,
                qualifying=self.qualifyings[4],
                driver=self.drivers[1],
            )
        self.assertIn(
            self.drivers[1].id,
            pc.get_used_regular_qualifying_drivers(player=self.missing, season=2026),
        )

    def test_malus_is_not_reduced_by_pupillo_discount(self):
        # Pupillo brings the Grand Prix choice to 0: the weekend still costs 30
        self._apply(self.qualifyings[0])
        race = self.qualifyings[0].weekend.races.get()
        first, second = self.drivers[:2]

        amounts, _ = pc.get_regular_race_spent_amounts(
            player=self.missing,
            race=race,
            driver_ids=[first.id, second.id],
            pupillo_driver_id=first.id,
            options_by_driver_id={
                first.id: {"cost": 10, "pupillo_discount": 20, "pupillo_cost": 0},
                second.id: {"cost": 10},
            },
        )

        self.assertEqual(sum(amounts.values()), 0)
        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, 2000 - 30)

    def test_penalty_is_charged_in_full_below_zero(self):
        # #341: no floor for penalties, and no last outbrake
        self.missing.available_credit = 10
        self.missing.save(update_fields=["available_credit"])

        self._apply(self.qualifyings[0])

        self.missing.refresh_from_db()
        self.assertEqual(self.missing.available_credit, -20)
        self.assertEqual(self._penalty(self.qualifyings[0]).credit_charged, 30)
        self.assertIsNone(self.missing.last_outbrake_race_id)

    def test_sprint_weekend_qualifying_has_no_penalty(self):
        qualifying = self._create_qualifying(6, weekend_type="sprint")

        self.assertEqual(self._apply(qualifying), [])



    def test_burned_driver_counts_for_the_team_limit(self):
        # QP1 chosen in round 1, QP2 burned in round 4: the team is at its limit
        PlayerQualifyingChoice.objects.create(
            player=self.missing, qualifying=self.qualifyings[0], driver=self.drivers[0]
        )
        for qualifying in self.qualifyings[1:4]:
            self._apply(qualifying)
        self.assertEqual(self._penalty(self.qualifyings[3]).burned_driver, self.drivers[1])

        with self.assertRaisesMessage(ValidationError, "2 volte"):
            pc.choose_regular_quali_driver(
                player=self.missing,
                qualifying=self.qualifyings[4],
                driver=self.drivers[2],
            )

    def test_burned_driver_skips_teams_at_their_limit(self):
        # QP1 and QP2 chosen: the team is at its limit, so QP3 is not available
        for qualifying, driver in zip(self.qualifyings[:2], self.drivers):
            PlayerQualifyingChoice.objects.create(
                player=self.missing, qualifying=qualifying, driver=driver
            )
        other_team = Team.objects.create(
            name="Other Team", short_name="OTH", api_id="t-oth", nationality="IT"
        )
        other = Driver.objects.create(
            first_name="Oth",
            last_name="Driver",
            number=89,
            short_name="OTH",
            team=other_team,
            season=2026,
            api_id="qp-drv-oth",
        )
        QualifyingResult.objects.create(
            qualifying=self.qualifyings[4], driver=other, position=4
        )
        for qualifying in self.qualifyings[2:5]:
            self._apply(qualifying)

        self.assertEqual(self._penalty(self.qualifyings[4]).burned_driver, other)

@override_settings(STORAGES=TEST_STORAGES)
class MissedRegularQualifyingChoicePagesTests(WeekendPagesFixture, TestCase):
    """#153: the missed qualifying penalty is shown to the player."""

    def setUp(self):
        super().setUp()
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        player = ChampionshipPlayer.objects.get(user=self.user)
        self.burned = Driver.objects.get(api_id="drv-smoke-1")
        PlayerQualifyingPenalty.objects.create(
            player=player,
            qualifying=self.regular_qualifying,
            burned_driver=self.burned,
            credit_charged=30,
        )
        self.client.force_login(self.user)

    def _args(self, event):
        return [self.championship.id, self.regular_weekend.id, event.id]

    def test_grand_prix_choice_shows_the_malus(self):
        response = self.client.get(
            reverse("regular_race_choice", args=self._args(self.regular_race))
        )

        self.assertContains(response, "Qualifica non scelta")
        self.assertContains(response, "penalità di 30 FM già scalata")
        # La riga nel riepilogo del costo è stata tolta dalla PR #357: resta il badge (#366).
        self.assertNotContains(response, "Penalità qualifica non scelta")

    def test_qualifying_results_show_malus_and_burned_driver(self):
        response = self.client.get(
            reverse("race_qualifying_results", args=self._args(self.regular_qualifying))
        )

        self.assertContains(response, "Penalità")
        self.assertContains(response, "30 FM scalati")
        self.assertContains(response, "pilota bruciato")
        self.assertContains(response, self.burned.last_name)


class ChampionshipJoinRequestTests(TestCase):
    """#75: requests to join a private championship, decided by a manager."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(username="capo", email="capo@example.com", password="password123")
        self.guest = User.objects.create_user(username="ospite", email="ospite@example.com", password="password123")
        self.stranger = User.objects.create_user(username="estraneo", email="estraneo@example.com", password="password123")

        self.championship = Championship.objects.create(name="Privato", year=2026)
        self.league = League.objects.create(championship=self.championship, name="Serie A")
        ChampionshipManager.objects.create(user=self.manager, championship=self.championship)

    def _request(self, **overrides):
        data = {
            "user": self.guest,
            "championship": self.championship,
            "player_name": "Ospite",
        }
        data.update(overrides)
        return join_requests.request_join(**data)

    def test_request_is_pending_and_does_not_enroll(self):
        join_request = self._request()

        self.assertEqual(join_request.status, ChampionshipJoinRequest.Status.PENDING)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_public_championship_is_joined_directly_not_requested(self):
        self.championship.is_private = False
        self.championship.save()

        with self.assertRaises(ValidationError):
            self._request()

    def test_manager_cannot_pick_a_league_of_another_championship(self):
        join_request = self._request()
        other = Championship.objects.create(name="Altro", year=2026)
        other_league = League.objects.create(championship=other, name="Estranea")

        with self.assertRaises(ValidationError):
            join_requests.approve(join_request, by=self.manager, league=other_league)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_second_pending_request_is_refused(self):
        self._request()

        with self.assertRaises(ValidationError):
            self._request(player_name="Altro nome")

    def test_taken_player_name_is_refused(self):
        ChampionshipPlayer.objects.create(
            user=self.stranger, championship=self.championship,
            league=self.league, player_name="Ospite",
        )

        with self.assertRaises(ValidationError):
            self._request()

    def test_already_enrolled_user_is_refused(self):
        ChampionshipPlayer.objects.create(
            user=self.guest, championship=self.championship,
            league=self.league, player_name="Già dentro",
        )

        with self.assertRaises(ValidationError):
            self._request()

    def test_approve_enrolls_the_player_in_the_league_chosen_by_the_manager(self):
        serie_b = League.objects.create(championship=self.championship, name="Serie B")
        join_request = self._request()

        player = join_requests.approve(join_request, by=self.manager, league=serie_b)

        self.assertEqual(player.user, self.guest)
        self.assertEqual(player.league, serie_b)
        self.assertEqual(player.player_name, "Ospite")
        join_request.refresh_from_db()
        self.assertEqual(join_request.status, ChampionshipJoinRequest.Status.ACCEPTED)

    def test_only_a_manager_can_decide(self):
        join_request = self._request()

        with self.assertRaises(PermissionDenied):
            join_requests.approve(join_request, by=self.stranger, league=self.league)
        with self.assertRaises(PermissionDenied):
            join_requests.reject(join_request, by=self.stranger)

    def test_a_decided_request_cannot_be_decided_again(self):
        join_request = self._request()
        join_requests.approve(join_request, by=self.manager, league=self.league)

        with self.assertRaises(ValidationError):
            join_requests.approve(join_request, by=self.manager, league=self.league)
        with self.assertRaises(ValidationError):
            join_requests.reject(join_request, by=self.manager)
        self.assertEqual(ChampionshipPlayer.objects.filter(user=self.guest).count(), 1)

    def test_approve_fails_if_the_name_was_taken_while_pending(self):
        join_request = self._request()
        ChampionshipPlayer.objects.create(
            user=self.stranger, championship=self.championship,
            league=self.league, player_name="Ospite",
        )

        with self.assertRaises(ValidationError):
            join_requests.approve(join_request, by=self.manager, league=self.league)
        join_request.refresh_from_db()
        self.assertEqual(join_request.status, ChampionshipJoinRequest.Status.PENDING)

    def test_reject_does_not_enroll_and_allows_a_new_request(self):
        join_request = self._request()

        join_requests.reject(join_request, by=self.manager)

        join_request.refresh_from_db()
        self.assertEqual(join_request.status, ChampionshipJoinRequest.Status.REJECTED)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())
        self._request()  # must not raise

    def _season_starts_in(self, qualifying_in):
        """First weekend of the championship's season; FP1 is a day before qualifying."""
        circuit = Circuit.objects.create(
            name="Albert Park", country="Australia", location="Melbourne", api_id="albert_park"
        )
        qualifying = timezone.now() + qualifying_in
        Weekend.objects.create(
            circuit=circuit, event_name="Australian GP", round_number=1,
            season=self.championship.year, weekend_type="regular",
            fp1_start=qualifying - timedelta(days=1), qualifying_start=qualifying,
        )

    def test_no_request_in_the_last_week_before_the_season(self):
        self._season_starts_in(timedelta(days=6))

        with self.assertRaises(ValidationError):
            self._request()

    def test_pending_request_can_be_approved_until_fp1(self):
        join_request = self._request()
        self._season_starts_in(timedelta(days=6))

        join_requests.approve(join_request, by=self.manager, league=self.league)

        self.assertTrue(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_pending_request_cannot_be_approved_after_fp1(self):
        join_request = self._request()
        self._season_starts_in(timedelta(hours=12))  # FP1 started 12 hours ago

        with self.assertRaises(ValidationError):
            join_requests.approve(join_request, by=self.manager, league=self.league)


class EnrollmentWindowTests(TestCase):
    """#148: joining closes a week before the first qualifying of the season,
    approving join requests closes at FP1 of the first weekend."""

    YEAR = 2031  # a season no other fixture uses

    def setUp(self):
        self.championship = Championship.objects.create(name="Aperto", year=self.YEAR)
        self.league = League.objects.create(championship=self.championship, name="Lega Unica")
        self.circuit = Circuit.objects.create(
            name="Albert Park", country="Australia", location="Melbourne", api_id="albert_park"
        )

    def _first_weekend(self, qualifying_in, weekend_type="regular", **extra):
        """First weekend of YEAR whose first qualifying starts `qualifying_in` from now."""
        qualifying = timezone.now() + qualifying_in
        dates = {"fp1_start": qualifying - timedelta(days=1)}
        if weekend_type == "sprint":
            dates.update(sprint_qualifying_start=qualifying, qualifying_start=qualifying + timedelta(days=1))
        else:
            dates.update(qualifying_start=qualifying)
        dates.update(extra)
        return Weekend.objects.create(
            circuit=self.circuit, event_name="Australian GP", round_number=1,
            season=self.YEAR, weekend_type=weekend_type, **dates,
        )

    def test_open_while_the_calendar_is_not_loaded(self):
        self.assertTrue(enrollment.enrollment_open(self.championship))
        self.assertTrue(enrollment.approval_open(self.championship))

    def test_open_more_than_a_week_before_the_first_qualifying(self):
        self._first_weekend(timedelta(days=8))

        self.assertTrue(enrollment.enrollment_open(self.championship))

    def test_closed_in_the_last_week_but_requests_can_still_be_approved(self):
        self._first_weekend(timedelta(days=6))

        self.assertFalse(enrollment.enrollment_open(self.championship))
        self.assertTrue(enrollment.approval_open(self.championship))

    def test_approval_closes_at_fp1_of_the_first_weekend(self):
        self._first_weekend(timedelta(hours=12))  # FP1 started 12 hours ago

        self.assertFalse(enrollment.approval_open(self.championship))

    def test_sprint_weekend_counts_from_the_sprint_qualifying(self):
        # Sprint qualifying in 6 days, regular qualifying in 7: already closed.
        self._first_weekend(timedelta(days=6), weekend_type="sprint")

        self.assertFalse(enrollment.enrollment_open(self.championship))

    def test_cancelled_opener_moves_the_deadline_to_the_first_gp_held(self):
        # #161: the opener in 3 days is cancelled, the next GP is in 10
        self._first_weekend(timedelta(days=3), deleted_at=timezone.now())
        Weekend.objects.create(
            circuit=self.circuit, event_name="Chinese GP", round_number=2,
            season=self.YEAR, qualifying_start=timezone.now() + timedelta(days=10),
        )

        self.assertTrue(enrollment.enrollment_open(self.championship))

    def test_finished_championship_is_closed(self):
        self.championship.active = False
        self.championship.save()

        self.assertFalse(enrollment.enrollment_open(self.championship))
        self.assertFalse(enrollment.approval_open(self.championship))

    def test_search_lists_only_open_championships(self):
        self._first_weekend(timedelta(days=3))
        next_year = Championship.objects.create(name="Prossimo", year=self.YEAR + 1)
        Championship.objects.create(name="Concluso", year=self.YEAR + 1, active=False)

        self.assertQuerySetEqual(enrollment.open_championships(), [next_year])

    def test_join_page_refuses_after_the_deadline(self):
        self._first_weekend(timedelta(days=3))
        user = get_user_model().objects.create_user(
            username="ritardatario", email="ritardatario@example.com", password="password123"
        )
        self.client.force_login(user)
        url = reverse("join_championship", args=[self.championship.id])

        self.assertRedirects(
            self.client.get(url), reverse("user_dashboard"), fetch_redirect_response=False
        )
        self.client.post(url, {"player_name": "Tardi", "league": self.league.id})
        self.assertFalse(ChampionshipPlayer.objects.filter(user=user).exists())


@override_settings(STORAGES=TEST_STORAGES)
class ManageJoinRequestViewsTests(TestCase):
    """#75: managers accept (choosing the league) or reject join requests from Manage → Players."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(username="capo", email="capo@example.com", password="password123")
        self.guest = User.objects.create_user(username="ospite", email="ospite@example.com", password="password123")
        self.championship = Championship.objects.create(name="Privato", year=2026)
        self.league_a = League.objects.create(championship=self.championship, name="Serie A")
        self.league_b = League.objects.create(championship=self.championship, name="Serie B")
        ChampionshipManager.objects.create(user=self.manager, championship=self.championship)
        self.join_request = join_requests.request_join(
            user=self.guest, championship=self.championship, player_name="Ospite"
        )
        self.players_url = reverse("championship_manage_players", args=[self.championship.id])

    def _url(self, action, join_request=None):
        join_request = join_request or self.join_request
        return reverse(
            f"championship_{action}_join_request", args=[join_request.championship_id, join_request.id]
        )

    def test_manager_sees_the_pending_request(self):
        self.client.force_login(self.manager)

        response = self.client.get(self.players_url)

        self.assertContains(response, "Richieste di accesso")
        self.assertContains(response, "Ospite")

    def test_accept_enrolls_in_the_chosen_league(self):
        self.client.force_login(self.manager)

        response = self.client.post(self._url("accept"), {"league": self.league_b.id})

        self.assertRedirects(response, self.players_url, fetch_redirect_response=False)
        player = ChampionshipPlayer.objects.get(user=self.guest)
        self.assertEqual(player.league, self.league_b)

    def test_accept_without_a_valid_league_enrolls_nobody(self):
        self.client.force_login(self.manager)

        self.client.post(self._url("accept"), {"league": "abc"})

        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_non_manager_cannot_accept(self):
        self.client.force_login(self.guest)

        self.client.post(self._url("accept"), {"league": self.league_a.id})

        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())

    def test_request_of_another_championship_is_not_found(self):
        other = Championship.objects.create(name="Altro", year=2026)
        self.client.force_login(self.manager)
        url = reverse("championship_accept_join_request", args=[other.id, self.join_request.id])
        ChampionshipManager.objects.create(user=self.manager, championship=other)

        response = self.client.post(url, {"league": self.league_a.id})

        self.assertEqual(response.status_code, 404)

    def test_reject_marks_the_request_rejected(self):
        self.client.force_login(self.manager)

        self.client.post(self._url("reject"))

        self.join_request.refresh_from_db()
        self.assertEqual(self.join_request.status, ChampionshipJoinRequest.Status.REJECTED)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())


@override_settings(STORAGES=TEST_STORAGES)
class PrivateJoinPageTests(TestCase):
    """#50: the join page of a private championship sends a request to the
    managers instead of enrolling; managers can still enrol themselves."""

    def setUp(self):
        User = get_user_model()
        self.manager = User.objects.create_user(username="capo", email="capo@example.com", password="password123")
        self.guest = User.objects.create_user(username="ospite", email="ospite@example.com", password="password123")
        self.championship = Championship.objects.create(name="Privato", year=2026)
        self.league = League.objects.create(championship=self.championship, name="Serie A")
        ChampionshipManager.objects.create(user=self.manager, championship=self.championship)
        self.url = reverse("join_championship", args=[self.championship.id])

    def test_page_asks_only_for_the_player_name(self):
        self.client.force_login(self.guest)

        response = self.client.get(self.url)

        self.assertContains(response, "Invia la richiesta")
        self.assertNotContains(response, 'name="league"')

    def test_post_sends_a_request_and_does_not_enroll(self):
        self.client.force_login(self.guest)

        response = self.client.post(self.url, {"player_name": "Ospite", "league": self.league.id})

        self.assertRedirects(response, reverse("user_dashboard"), fetch_redirect_response=False)
        self.assertFalse(ChampionshipPlayer.objects.filter(user=self.guest).exists())
        self.assertTrue(
            ChampionshipJoinRequest.objects.filter(
                user=self.guest, championship=self.championship,
                status=ChampionshipJoinRequest.Status.PENDING,
            ).exists()
        )

    def test_pending_request_is_not_sent_twice(self):
        self.client.force_login(self.guest)
        self.client.post(self.url, {"player_name": "Ospite"})

        response = self.client.get(self.url)

        self.assertRedirects(response, reverse("user_dashboard"), fetch_redirect_response=False)
        self.assertEqual(ChampionshipJoinRequest.objects.filter(user=self.guest).count(), 1)

    def test_service_errors_are_shown_on_the_form(self):
        ChampionshipPlayer.objects.create(
            user=self.manager, championship=self.championship, league=self.league, player_name="Preso"
        )
        self.client.force_login(self.guest)

        response = self.client.post(self.url, {"player_name": "Preso"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "già stato usato")
        self.assertFalse(ChampionshipJoinRequest.objects.exists())

    def test_manager_enrols_directly(self):
        self.client.force_login(self.manager)

        self.client.post(self.url, {"player_name": "Capo", "league": self.league.id})

        self.assertTrue(ChampionshipPlayer.objects.filter(user=self.manager).exists())


@override_settings(STORAGES=TEST_STORAGES)
class ChampionshipSearchPageTests(TestCase):
    """#72: search lists only championships open to new players, with the right action."""

    YEAR = 2031  # no calendar loaded: enrollment is open

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="cercatore", email="cercatore@example.com", password="password123"
        )
        self.client.force_login(self.user)
        self.url = reverse("championship_search")

    def _championship(self, name, **extra):
        championship = Championship.objects.create(name=name, year=self.YEAR, **extra)
        League.objects.create(championship=championship, name="Lega Unica")
        return championship

    def test_lists_open_championships_with_their_action(self):
        public = self._championship("Pubblico Cup", is_private=False)
        private = self._championship("Privato Cup")

        response = self.client.get(self.url)

        self.assertContains(response, "Pubblico Cup")
        self.assertContains(response, "Privato Cup")
        join_public = reverse("join_championship", args=[public.id])
        join_private = reverse("join_championship", args=[private.id])
        self.assertContains(response, f'href="{join_public}" class="btn-primary w-full">Iscriviti')
        self.assertContains(response, f'href="{join_private}" class="btn-secondary w-full">Richiedi accesso')

    def test_hides_finished_and_closed_championships(self):
        self._championship("Concluso Cup", active=False)
        Championship.objects.create(name="Iniziato Cup", year=2026)
        circuit = Circuit.objects.create(name="Monza", country="Italy", location="Monza", api_id="monza")
        Weekend.objects.create(
            circuit=circuit, event_name="Italian GP", round_number=1, season=2026,
            weekend_type="regular", qualifying_start=timezone.now() + timedelta(days=2),
        )

        response = self.client.get(self.url)

        self.assertNotContains(response, "Concluso Cup")
        self.assertNotContains(response, "Iniziato Cup")
        self.assertContains(response, "Nessun campionato accetta iscrizioni")

    def test_filters_by_name(self):
        self._championship("Amici del Bar")
        self._championship("Colleghi")

        response = self.client.get(self.url, {"q": "bar"})

        # Card titles only: the datalist suggests every open name.
        self.assertContains(response, ">Amici del Bar</h2>")
        self.assertNotContains(response, ">Colleghi</h2>")

    def test_shows_enrolled_and_pending_states(self):
        enrolled = self._championship("Già Dentro", is_private=False)
        ChampionshipPlayer.objects.create(
            user=self.user, championship=enrolled, league=enrolled.leagues.get(), player_name="Io"
        )
        pending = self._championship("In Attesa")
        join_requests.request_join(user=self.user, championship=pending, player_name="Io")

        response = self.client.get(self.url)

        self.assertContains(response, reverse("championship_dashboard", args=[enrolled.id]))
        self.assertContains(response, "Richiesta in attesa del manager")
        self.assertNotContains(response, reverse("join_championship", args=[pending.id]))

    def test_suggests_the_names_of_open_championships_while_typing(self):
        self._championship("Amici del Bar")
        self._championship("Chiuso", active=False)

        response = self.client.get(self.url, {"q": "nessun risultato"})

        self.assertContains(response, 'list="championship-names"')
        self.assertContains(response, '<option value="Amici del Bar">')
        self.assertNotContains(response, '<option value="Chiuso">')

    def test_counts_players(self):
        championship = self._championship("Contati", is_private=False)
        other = get_user_model().objects.create_user(username="altro", email="altro@example.com", password="password123")
        ChampionshipPlayer.objects.create(
            user=other, championship=championship, league=championship.leagues.get(), player_name="Altro"
        )

        self.assertContains(self.client.get(self.url), "1 giocatore<")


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


@override_settings(STORAGES=TEST_STORAGES)
class SeasonStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#168, E.2: with the same points, one test per tie-breaker, the two
    players equal on all the previous ones. «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_season_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _gp(self, player, points):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.regular_race,
            credit_spent=0,
            fia_points=0,
            total_points=points,
        )

    def test_points_come_first(self):
        ChampionshipPlayer.objects.filter(id=self.me.id).update(total_score=10)
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=500
        )

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_1_more_qualifying_points(self):
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=100
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_fewer_sucate(self):
        self._gp(self.me, rules.SUCATA_POINTS)  # limit included
        self._gp(self.other, rules.SUCATA_POINTS + 1)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_3_more_magate(self):
        self._gp(self.me, rules.MAGATA_POINTS - 1)
        self._gp(self.other, rules.MAGATA_POINTS)  # limit included

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_4_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_5_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_pages_show_the_order_and_the_qualifying_points(self):
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=100
        )
        self.client.force_login(self.user)

        for name in ("championship_general_standings", "championship_league_standings"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.championship.id]))

                rows = response.context["standings_rows"]
                self.assertEqual(
                    [row["player"].player_name for row in rows], ["bruno", "Giocatore"]
                )
                self.assertEqual(rows[0]["values"]["qualifying_points"], "100")
                self.assertContains(response, "Qualifica ∂")
                self.assertContains(response, "A parità di punti")


@override_settings(STORAGES=TEST_STORAGES)
class SprintStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#169, D.3: with the same Sprint points, one test per tie-breaker, the
    two players equal on all the previous ones. «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_sprint_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _sprint(self, player, *, fia=0, bonus=0, spent=0):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.sprint_race,
            credit_spent=spent,
            fia_points=fia,
            point_modifier=bonus,
            total_points=fia + bonus,
        )

    def _sprint_qualifying_choice(self, player, *, started):
        self.sprint_weekend.sprint_qualifying_start = timezone.now() + timedelta(
            hours=-1 if started else 1
        )
        self.sprint_weekend.save()
        for slot in ("sq1", "sq2"):  # several rows, one choice
            PlayerSprintQualifyingChoice.objects.create(
                player=player,
                qualifying=self.sprint_qualifying,
                driver=Driver.objects.get(api_id=f"drv-smoke-{slot[-1]}"),
                selection_slot=slot,
            )

    def test_points_come_first(self):
        self._sprint(self.me, fia=1)
        self._sprint_qualifying_choice(self.other, started=True)

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_1_more_sprint_race_choices(self):
        self._sprint(self.other)  # chose, 0 points

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_more_sprint_qualifying_choices(self):
        self._sprint_qualifying_choice(self.other, started=True)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_a_future_sprint_qualifying_choice_does_not_count(self):
        self._sprint_qualifying_choice(self.other, started=False)

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_3_more_sprint_qualifying_bonus(self):
        self._sprint(self.me, fia=3)
        self._sprint(self.other, fia=1, bonus=2)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_4_fewer_credits_spent_in_the_sprints(self):
        self._sprint(self.me, spent=20)
        self._sprint(self.other, spent=10)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_5_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_6_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_page_shows_the_order_and_the_tie_breakers(self):
        self._sprint_qualifying_choice(self.other, started=True)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_sprint_standings", args=[self.championship.id])
        )

        rows = response.context["standings_rows"]
        self.assertEqual(
            [row["player"].player_name for row in rows], ["bruno", "Giocatore"]
        )
        self.assertEqual(rows[0]["values"]["sprint_qualifying_choices"], "1")
        self.assertContains(response, "Qualifiche Sprint")
        self.assertContains(response, "A parità di punti")


@override_settings(STORAGES=TEST_STORAGES)
class QualifyingStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#169: qualifying standings by ∂, then the general tie-breakers.
    «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_qualifying_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _gp(self, player, points):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.regular_race,
            credit_spent=0,
            fia_points=0,
            total_points=points,
        )

    def test_qualifying_points_come_first_not_the_general_points(self):
        ChampionshipPlayer.objects.filter(id=self.me.id).update(total_score=100)
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=10
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_fewer_sucate(self):
        self._gp(self.me, rules.SUCATA_POINTS)
        self._gp(self.other, rules.SUCATA_POINTS + 1)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_more_magate(self):
        self._gp(self.me, rules.MAGATA_POINTS - 1)
        self._gp(self.other, rules.MAGATA_POINTS)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_page_follows_the_order(self):
        self._gp(self.me, rules.SUCATA_POINTS)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_qualifying_standings", args=[self.championship.id])
        )

        self.assertEqual(
            [row["player"].player_name for row in response.context["standings_rows"]],
            ["bruno", "Giocatore"],
        )
        self.assertContains(response, "A parità di punti")


class ProductionHstsTests(TestCase):
    """#294: in produzione le risposte HTTPS chiedono al browser di usare solo
    HTTPS per un giorno, senza sottodomini né preload; in sviluppo niente HSTS."""

    def _settings(self, debug):
        import runpy
        from pathlib import Path

        path = Path(django_settings.BASE_DIR) / "FantaF1" / "settings.py"
        with patch.dict("os.environ", {"DEBUG": debug}):
            return runpy.run_path(str(path))

    def test_production_settings_enable_hsts_for_one_day(self):
        production = self._settings("False")

        self.assertEqual(production["SECURE_HSTS_SECONDS"], 86400)
        self.assertNotIn("SECURE_HSTS_INCLUDE_SUBDOMAINS", production)
        self.assertNotIn("SECURE_HSTS_PRELOAD", production)

    def test_development_settings_have_no_hsts(self):
        self.assertNotIn("SECURE_HSTS_SECONDS", self._settings("True"))

    @override_settings(
        STORAGES=TEST_STORAGES, SECURE_HSTS_SECONDS=86400, SECURE_SSL_REDIRECT=False
    )
    def test_https_responses_carry_the_header(self):
        response = self.client.get(reverse("game_rules"), secure=True)

        self.assertEqual(response["Strict-Transport-Security"], "max-age=86400")


@override_settings(
    STORAGES=TEST_STORAGES,
    GOOGLE_CLIENT_ID="client-id.apps.googleusercontent.com",
    GOOGLE_CLIENT_SECRET="secret",
)
class GoogleSignInTests(TestCase):
    """#363: sign-in and sign-up with Google."""

    CLAIMS = {
        "sub": "google-123",
        "email": "mario.rossi@gmail.com",
        "email_verified": True,
        "given_name": "Mario",
        "family_name": "Rossi",
    }

    def _callback(self, claims=None, next_url=None):
        # google_login stores state/next in the session as in the real flow;
        # the token exchange is replaced by the claims.
        self.client.get(reverse("google_login"), {"next": next_url} if next_url else {})
        with patch(
            "fantaApp.services.google_auth.fetch_claims",
            return_value=claims or self.CLAIMS,
        ):
            return self.client.get(
                reverse("google_callback"), {"code": "c", "state": "s"}
            )

    def _logged_user(self):
        return int(self.client.session["_auth_user_id"])

    def test_login_redirects_to_google_with_state(self):
        response = self.client.get(reverse("google_login"))

        self.assertTrue(response.url.startswith("https://accounts.google.com/"))
        self.assertIn(f"state={self.client.session['google_oauth_state']}", response.url)

    @override_settings(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="")
    def test_disabled_without_client(self):
        self.assertEqual(self.client.get(reverse("google_login")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("login")), "Continua con Google")

    def test_forged_state_is_rejected(self):
        self.client.get(reverse("google_login"))

        response = self.client.get(
            reverse("google_callback"), {"code": "c", "state": "forged"}
        )

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_known_google_account_logs_in(self):
        user = get_user_model().objects.create_user(
            "mario", "altra@example.com", google_sub="google-123"
        )

        response = self._callback()

        self.assertRedirects(response, reverse("user_dashboard"), fetch_redirect_response=False)
        self.assertEqual(self._logged_user(), user.pk)

    def test_same_email_links_the_existing_account(self):
        user = get_user_model().objects.create_user(
            "mario", "Mario.Rossi@gmail.com", "pw123456!"
        )

        self._callback()

        user.refresh_from_db()
        self.assertEqual(user.google_sub, "google-123")
        self.assertEqual(self._logged_user(), user.pk)

    def test_email_of_another_google_account_is_rejected(self):
        get_user_model().objects.create_user(
            "mario", "mario.rossi@gmail.com", google_sub="google-999"
        )

        response = self._callback()

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_new_user_chooses_username_and_signs_up(self):
        get_user_model().objects.create_user("mario.rossi", "x@example.com")

        response = self._callback(next_url=reverse("account"))
        self.assertRedirects(response, reverse("google_signup"), fetch_redirect_response=False)
        # The suggestion skips the taken username.
        self.assertContains(self.client.get(reverse("google_signup")), 'value="mario.rossi2"')

        response = self.client.post(reverse("google_signup"), {"username": "SuperMario"})

        self.assertRedirects(response, reverse("account"), fetch_redirect_response=False)
        user = get_user_model().objects.get(username="SuperMario")
        self.assertEqual(
            (user.email, user.first_name, user.google_sub),
            ("mario.rossi@gmail.com", "Mario", "google-123"),
        )
        self.assertFalse(user.has_usable_password())
        self.assertEqual(self._logged_user(), user.pk)

    def test_signup_without_google_goes_to_login(self):
        response = self.client.get(reverse("google_signup"))

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_google_user_sets_a_password(self):
        user = get_user_model().objects.create_user("mario", "m@example.com")
        user.set_unusable_password()
        user.save()
        self.client.force_login(user)

        self.assertContains(self.client.get(reverse("account_security")), "Imposta una password")
        self.client.post(
            reverse("account_security"),
            {"new_password1": "Rossa-Monza-1950", "new_password2": "Rossa-Monza-1950"},
        )

        user.refresh_from_db()
        self.assertTrue(user.check_password("Rossa-Monza-1950"))


@override_settings(GOOGLE_CLIENT_ID="client-id")
class GoogleIdTokenTests(TestCase):
    """#363: the id_token is trusted only if signed by Google for this client."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from cryptography.hazmat.primitives.asymmetric import rsa

        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _verify(self, nonce="n", **overrides):
        import jwt
        from fantaApp.services import google_auth

        now = int(timezone.now().timestamp())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "client-id",
            "sub": "google-123",
            "email": "m@gmail.com",
            "email_verified": True,
            "nonce": "n",
            "iat": now,
            "exp": now + 600,
            **overrides,
        }
        token = jwt.encode(claims, self.private_key, algorithm="RS256")
        signing_key = SimpleNamespace(key=self.private_key.public_key())
        with patch.object(
            google_auth._jwks_client, "get_signing_key_from_jwt", return_value=signing_key
        ):
            return google_auth.verify_id_token(token, nonce)

    def test_valid_token(self):
        self.assertEqual(self._verify()["sub"], "google-123")

    def test_untrusted_tokens_are_rejected(self):
        from fantaApp.services.google_auth import GoogleAuthError

        cases = {
            "other client": {"aud": "someone-else"},
            "other issuer": {"iss": "https://evil.example.com"},
            "expired": {"exp": int(timezone.now().timestamp()) - 10},
            "replayed nonce": {"nonce": "old"},
            "unverified email": {"email_verified": False},
        }
        for name, overrides in cases.items():
            with self.subTest(name), self.assertRaises(GoogleAuthError):
                self._verify(**overrides)

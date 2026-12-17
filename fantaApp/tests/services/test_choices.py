from datetime import timedelta
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    Driver,
    League,
    PlayerQualifyingMultiChoice,
    PlayerRaceChoice,
    PlayerSprintQualifyingChoice,
    Qualifying,
    QualifyingResult,
    Race,
    RaceStartingGrid,
    Team,
    Weekend,
)
from fantaApp.services import (
    bonuses,
    costs,
    credit_consolidation as su,
    player_choices as pc,
    rules,
)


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
        hit_positions = {"sq1": 17, "sq2": 11, "sq3": 6}
        for slot, expected_by_position in cases.items():
            # Cascade: the other slots are hit, so only this one decides
            for other_slot, position in hit_positions.items():
                RaceStartingGrid.objects.filter(
                    race=self.sprint_race, driver=slots[other_slot]
                ).update(position=position)
            for position, expected in expected_by_position.items():
                with self.subTest(slot=slot, position=position):
                    RaceStartingGrid.objects.filter(
                        race=self.sprint_race, driver=slots[slot]
                    ).update(position=position)
                    bonus = bonuses.get_sprint_qualifying_bonus(
                        player=self.player, qualifying=self.sprint_qualifying
                    )
                    self.assertEqual(bonus[f"{slot}_hit"], expected)

    def test_no_sprint_qualifying_pick_gives_no_bonus(self):
        """#240: Sprint Qualifying is optional, no pick means no discount and no points."""
        bonus = bonuses.get_sprint_race_bonus(player=self.player, race=self.sprint_race)
        self.assertEqual(
            bonus, {"level": "none", "credit_discount": 0, "points_modifier": 0}
        )

        # Full price, nothing taken off
        self.player.available_credit = 100
        self.player.save(update_fields=["available_credit"])
        spent = pc.choose_sprint_race_drivers(
            player=self.player, race=self.sprint_race, drivers=[self.driver_1]
        )
        self.assertEqual(spent, costs.get_sprint_race_driver_cost(1))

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

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    ChampionshipPlayer,
    Driver,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingPenalty,
    PlayerSprintQualifyingChoice,
    QualifyingResult,
    Race,
    RaceStartingGrid,
    Team,
)
from fantaApp.services import bonuses
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture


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

    def test_sq3_without_sq1_hits_nothing(self):
        self._pick(sq1=1, sq2=12, sq3=8)

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(
            pick["ticks"], [("SQ1", False), ("SQ2", False), ("SQ3", False)]
        )
        self.assertEqual(pick["points_modifier"], 0)
        rule = bonuses.get_qualifying_sprint_bonus_rule("made")
        self.assertEqual(pick["credit_discount"], rule["credit_discount"])

    def test_sq3_without_sq2_stops_at_sq1(self):
        self._pick(sq1=18, sq2=2, sq3=8)

        response = self.client.get(self.url)

        pick = response.context["pick"]
        self.assertEqual(pick["ticks"], [("SQ1", True), ("SQ2", False), ("SQ3", False)])
        rule = bonuses.get_qualifying_sprint_bonus_rule("sq1_hit")
        self.assertEqual(pick["points_modifier"], rule["points_modifier"])
        self.assertEqual(pick["credit_discount"], rule["credit_discount"])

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

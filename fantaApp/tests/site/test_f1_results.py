from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Circuit,
    Driver,
    DriverStanding,
    Team,
    Weekend,
    WeekendParticipant,
)
from fantaApp.tests.base import WeekendPagesFixture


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

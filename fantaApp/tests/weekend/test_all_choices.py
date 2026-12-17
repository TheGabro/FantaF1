from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    ChampionshipManager,
    ChampionshipPlayer,
    Driver,
    League,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerRaceChoice,
    PlayerRaceResult,
    PlayerSprintQualifyingChoice,
    QualifyingResult,
    Race,
    RaceStartingGrid,
    Team,
)
from fantaApp.services import bonuses
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture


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

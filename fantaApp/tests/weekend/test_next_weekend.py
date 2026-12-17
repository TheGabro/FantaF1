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
    PlayerRaceChoice,
    Qualifying,
    Race,
    Weekend,
)
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture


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

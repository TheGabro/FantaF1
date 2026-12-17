from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    League,
    Weekend,
)
from fantaApp.services import rules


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

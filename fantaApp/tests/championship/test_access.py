from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.views.generic import RedirectView

from fantaApp import urls as fanta_urls
from fantaApp.models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    League,
    PlayerRaceChoice,
)
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture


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

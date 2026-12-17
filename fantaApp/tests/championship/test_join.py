from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    League,
    PlayerRaceResult,
    Weekend,
)
from fantaApp.services import join_requests, rules
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture
from fantaApp.views import invites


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

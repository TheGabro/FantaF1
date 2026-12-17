from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    Driver,
    League,
    PlayerQualifyingChoice,
    PlayerRaceChoice,
)
from fantaApp.services import join_requests
from fantaApp.tests.base import WeekendPagesFixture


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

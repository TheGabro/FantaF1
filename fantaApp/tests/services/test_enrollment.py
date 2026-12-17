from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipJoinRequest,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    League,
    Weekend,
)
from fantaApp.services import enrollment, join_requests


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

from datetime import datetime, timezone as dt_timezone

from django.test import TestCase
from django.urls import reverse

from fantaApp import urls as fanta_urls
from fantaApp.tests.base import WeekendPagesFixture


class PageSmokeTests(WeekendPagesFixture, TestCase):
    """Rete di sicurezza per i refactoring (#53): ogni rotta si apre senza errori."""

    # Azioni, non pagine: hanno i loro test (InviteAndJoinTests, LoginNextRedirectTests,
    # ChampionshipManageTests, ManageJoinRequestViewsTests, GoogleSignInTests).
    ACTIONS = {
        "logout",
        "google_login",
        "google_callback",
        "google_signup",
        "invite_redeem",
        "invite_accept",
        "championship_promote_manager",
        "championship_demote_manager",
        "championship_accept_join_request",
        "championship_reject_join_request",
    }
    # Indirizzi vecchi rimandati ai nuovi (#89): li prova LegacyUrlRedirectTests.
    LEGACY_REDIRECTS = {
        "legacy_user_dashboard",
        "legacy_championship_dashboard",
        "legacy_invite_accept",
    }
    # File cercati nella radice del sito (#296): li prova SiteIconsTests.
    ROOT_FILES = {"favicon"}

    def test_every_route_is_covered(self):
        routes = {p.name for p in fanta_urls.urlpatterns}

        self.assertEqual(
            routes,
            set(self.pages())
            | self.PUBLIC_PAGES
            | self.ACTIONS
            | self.LEGACY_REDIRECTS
            | set(self.PUBLIC_PAGES_WITH_ARGS)
            | self.ROOT_FILES,
        )

    def test_public_pages_with_arguments_open_for_anonymous_users(self):
        for name, args in self.PUBLIC_PAGES_WITH_ARGS.items():
            with self.subTest(route=name):
                response = self.client.get(reverse(name, args=args))
                self.assertEqual(response.status_code, 200)

    def test_public_pages_open_for_anonymous_users(self):
        for name in self.PUBLIC_PAGES:
            with self.subTest(route=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_every_page_opens_for_an_enrolled_player(self):
        self.client.force_login(self.user)

        for name, args in self.pages().items():
            with self.subTest(route=name):
                self.assertEqual(
                    self.client.get(reverse(name, args=args)).status_code, 200
                )

    def test_game_page_opens_for_a_logged_in_user(self):
        # A differenza di home, /game/ non rimanda alla dashboard chi è autenticato.
        self.client.force_login(self.user)

        self.assertEqual(self.client.get(reverse("game")).status_code, 200)

    def test_protected_pages_redirect_anonymous_users_to_login(self):
        for name, args in self.pages().items():
            url = reverse(name, args=args)
            with self.subTest(route=name):
                self.assertRedirects(
                    self.client.get(url),
                    f"{reverse('login')}?next={url}",
                    fetch_redirect_response=False,
                )


class ItalianDatesTests(WeekendPagesFixture, TestCase):
    """Le pagine mostrano date in italiano e in ora italiana, il DB resta in UTC (#91)."""

    def test_weekend_page_shows_italian_names_and_rome_time(self):
        # Luglio: ora legale, Roma è UTC+2.
        self.regular_weekend.qualifying_start = datetime(
            2026, 7, 4, 13, 0, tzinfo=dt_timezone.utc
        )
        self.regular_weekend.race_start = datetime(
            2026, 7, 5, 13, 0, tzinfo=dt_timezone.utc
        )
        self.regular_weekend.save()
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                "weekend_details", args=[self.championship.id, self.regular_weekend.id]
            )
        )

        self.assertContains(response, "5 luglio 2026")
        self.assertContains(response, "Sab 4 Lug · 15:00")
        self.assertContains(response, "Dom 5 Lug · 15:00")

    def test_next_weekend_countdown_is_in_italian(self):
        # La fixture fa partire il primo weekend fra 7 giorni.
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        # timeuntil separa numero e unità con uno spazio non divisibile.
        self.assertContains(response, "fra 6 giorni")

    def test_form_errors_are_in_italian(self):
        response = self.client.post(reverse("register"), {})

        self.assertContains(response, "Questo campo è obbligatorio.")


class LegacyUrlRedirectTests(TestCase):
    """#89: gli indirizzi vecchi rimasti in segnalibri e chat portano alle pagine nuove."""

    def test_old_paths_redirect_to_the_new_ones(self):
        cases = {
            "/dashboard/account/": reverse("user_dashboard"),
            "/dashboard/championships/7/": reverse("championship_dashboard", args=[7]),
            "/campionati/invito/abc123/": reverse("invite_accept", args=["abc123"]),
        }
        for old, new in cases.items():
            with self.subTest(old=old):
                self.assertRedirects(
                    self.client.get(old),
                    new,
                    status_code=301,
                    fetch_redirect_response=False,
                )

    def test_new_paths_are_in_english(self):
        self.assertEqual(reverse("user_dashboard"), "/championships/")
        self.assertEqual(
            reverse("championship_league_standings", args=[7]),
            "/championships/7/standings/league/",
        )
        self.assertEqual(
            reverse("weekend_details", args=[7, 3]), "/championships/7/weekends/3/"
        )

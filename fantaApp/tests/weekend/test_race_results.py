from datetime import timedelta

from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import ChampionshipPlayer, Driver, PlayerRaceChoice, Race
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture
from fantaApp.views import weekend as weekend_views


class GrandPrixResultsStateTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#191: i risultati del GP si aprono dal via, con la propria scelta e lo
    stato della gara finché i risultati non sono importati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_results",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )
        player = ChampionshipPlayer.objects.get(user=self.user)
        PlayerRaceChoice.objects.create(
            player=player,
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=120,
            is_pupillo=True,
        )

    def _race_started(self, ago, *, with_results=False):
        self.regular_weekend.race_start = timezone.now() - ago
        self.regular_weekend.save()
        if not with_results:
            self.regular_race.entries.all().delete()

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.regular_race.entries.all().delete()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response,
            reverse(
                "weekend_details",
                args=[self.championship.id, self.regular_weekend.id],
            )
            + "?from=play",
            fetch_redirect_response=False,
        )

    def test_during_the_race_shows_the_choice_and_race_in_progress(self):
        self._race_started(timedelta(hours=2, minutes=59))

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, "La tua gara")
        self.assertContains(response, "Smoke1")
        self.assertContains(response, "★ Pupillo")
        self.assertNotContains(response, "Punti guadagnati")

    def test_after_three_hours_without_results_says_not_published(self):
        self._race_started(timedelta(hours=3, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")
        self.assertNotContains(response, "Gara in corso")
        self.assertContains(response, "Smoke1")

    def test_with_results_shows_the_classification(self):
        self._race_started(timedelta(hours=1), with_results=True)

        response = self.client.get(self.url)

        self.assertEqual(response.context["session_state"], "results")
        self.assertNotContains(response, "Gara in corso")
        self.assertContains(response, "Punti guadagnati")

    def test_non_players_see_only_the_race_state(self):
        self._race_started(timedelta(hours=1))
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertNotContains(response, "La tua gara")


class ResultsButtonTests(WeekendPagesFixture, TestCase):
    """#353: una sola funzione costruisce il pulsante verso i risultati di una
    sessione del weekend, gara o qualifica (#198, #199, #200)."""

    def _button(self, session, query=""):
        request = RequestFactory().get(f"/scelta/{query}")
        return weekend_views._results_button(
            request, self.championship, session.weekend, session
        )

    def test_points_to_the_results_page_of_each_session(self):
        c = self.championship.id
        cases = [
            (self.regular_qualifying, "race_qualifying_results"),
            (self.sprint_qualifying, "sprint_race_qualifying_results"),
            (self.regular_race, "regular_race_results"),
            (self.sprint_race, "sprint_race_results"),
        ]
        for session, url_name in cases:
            with self.subTest(url_name=url_name):
                url = reverse(url_name, args=[c, session.weekend_id, session.id])

                self.assertEqual(
                    self._button(session, "?from=play"),
                    {"url": f"{url}?from=play", "available": True},
                )
                self.assertEqual(self._button(session)["url"], url)

    def test_not_available_without_the_classification(self):
        self.sprint_qualifying.qualifying_entries.all().delete()
        self.sprint_race.entries.all().delete()

        self.assertFalse(self._button(self.sprint_qualifying)["available"])
        self.assertFalse(self._button(self.sprint_race)["available"])
        # Le altre sessioni hanno la classifica: restano attive.
        self.assertTrue(self._button(self.regular_qualifying)["available"])
        self.assertTrue(self._button(self.regular_race)["available"])

    def test_no_button_without_the_session(self):
        request = RequestFactory().get("/scelta/")

        self.assertIsNone(
            weekend_views._results_button(
                request, self.championship, self.regular_weekend, None
            )
        )


class ResultsSessionBarTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#283: nei risultati la barra delle sessioni del weekend, senza il
    riepilogo, per chiunque apra i risultati."""

    def setUp(self):
        super().setUp()
        self.c = self.championship.id

    def _start_sprint_weekend(self):
        past = timezone.now() - timedelta(days=1)
        self.sprint_weekend.sprint_qualifying_start = past
        self.sprint_weekend.sprint_start = past
        self.sprint_weekend.qualifying_start = past
        self.sprint_weekend.race_start = past
        self.sprint_weekend.save()

    def test_grand_prix_results_in_a_sprint_weekend(self):
        self._start_sprint_weekend()
        self.client.force_login(self.user)
        w = self.sprint_weekend.id
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")

        response = self.client.get(
            reverse("regular_race_results", args=[self.c, w, gp.id]) + "?from=play"
        )

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertEqual(
            list(bar), ["Qualifiche Sprint", "Sprint", "Qualifiche", "Gran Premio"]
        )
        # Le Qualifiche Sprint hanno i loro risultati (#197).
        self.assertEqual(
            bar["Qualifiche Sprint"]["url"],
            reverse(
                "sprint_race_qualifying_results",
                args=[self.c, w, self.sprint_qualifying.id],
            )
            + "?from=play",
        )
        self.assertEqual(
            bar["Sprint"]["url"],
            reverse("sprint_race_results", args=[self.c, w, self.sprint_race.id])
            + "?from=play",
        )
        self.assertEqual(
            bar["Qualifiche"]["url"],
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.sprint_weekend_qualifying.id],
            )
            + "?from=play",
        )
        self.assertTrue(bar["Gran Premio"]["active"])
        self.assertContains(response, 'aria-current="page">Gran Premio</span>')

    def test_qualifying_results_before_the_race(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)
        w = self.regular_weekend.id

        response = self.client.get(
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.regular_qualifying.id],
            )
        )

        bar = response.context["session_bar"]
        self.assertEqual(
            [(item["label"], item["active"]) for item in bar],
            [("Qualifiche", True), ("Gran Premio", False)],
        )
        self.assertEqual(bar[1]["reason"], "Dal via")
        self.assertContains(response, 'aria-disabled="true" title="Dal via"')

    def test_results_links_do_not_carry_the_league(self):
        # La lega è un filtro delle scelte di tutti: i risultati non lo usano.
        self._start_sprint_weekend()
        self.client.force_login(self.user)
        w = self.sprint_weekend.id
        url = reverse("sprint_race_results", args=[self.c, w, self.sprint_race.id])

        response = self.client.get(url + f"?league={self.league.id}")

        bar = {item["label"]: item for item in response.context["session_bar"]}
        gp = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        self.assertEqual(
            bar["Gran Premio"]["url"],
            reverse("regular_race_results", args=[self.c, w, gp.id]),
        )

    def test_outsiders_see_the_bar_too(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(days=1)
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.outsider)
        w = self.regular_weekend.id

        response = self.client.get(
            reverse("regular_race_results", args=[self.c, w, self.regular_race.id])
        )

        bar = {item["label"]: item for item in response.context["session_bar"]}
        self.assertEqual(
            bar["Qualifiche"]["url"],
            reverse(
                "race_qualifying_results",
                args=[self.c, w, self.regular_qualifying.id],
            ),
        )
        self.assertIsNone(response.context["all_choices_url"])


class ResultsAllChoicesButtonTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#209, #210, #211, #212: dai risultati di GP, Sprint e qualifiche il
    pulsante «Scelte di tutti» porta a #203, #204 e #205/#206, solo per
    giocatori e manager del campionato."""

    def setUp(self):
        super().setUp()
        c = self.championship.id
        self.results_url = reverse(
            "regular_race_results",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.all_choices_url = reverse(
            "regular_race_all_choices",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )

    def test_players_see_the_button(self):
        self.client.force_login(self.user)

        response = self.client.get(self.results_url)

        self.assertContains(response, f'href="{self.all_choices_url}"')
        self.assertContains(response, "Scelte di tutti")

    def test_outsiders_do_not(self):
        self.client.force_login(self.outsider)

        response = self.client.get(self.results_url)

        self.assertNotContains(response, "Scelte di tutti")

    def test_sprint_results_link_to_the_sprint_choices(self):
        self.client.force_login(self.user)
        args = [self.championship.id, self.sprint_weekend.id, self.sprint_race.id]

        response = self.client.get(reverse("sprint_race_results", args=args))

        self.assertContains(
            response, f'href="{reverse("sprint_race_all_choices", args=args)}"'
        )

    def test_saturday_qualifying_results_link_to_its_choices(self):
        self.client.force_login(self.user)
        args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(
            response,
            f'href="{reverse("race_qualifying_all_choices", args=args)}"',
        )

    def test_sprint_weekend_qualifying_results_link_to_its_choices(self):
        # Pagina aperta dal via, ancora senza classifica.
        self.sprint_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()
        self.client.force_login(self.user)
        args = [
            self.championship.id,
            self.sprint_weekend.id,
            self.sprint_weekend_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(
            response,
            f'href="{reverse("race_qualifying_all_choices", args=args)}"',
        )

    def test_outsiders_do_not_on_the_qualifying_results(self):
        self.client.force_login(self.outsider)
        args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        ]

        response = self.client.get(reverse("race_qualifying_results", args=args))

        self.assertContains(response, "1:21.123")  # la classifica la vedono
        self.assertNotContains(response, "Scelte di tutti")


class GrandPrixResultsStartingGridTests(WeekendPagesFixture, TestCase):
    """#233: nei risultati del GP la griglia di partenza in sola lettura, in una
    seconda scheda con i risultati, da sola durante la gara."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_results",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )
        self.pupillo = Driver.objects.get(api_id="drv-smoke-2")
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.regular_race,
            driver=self.pupillo,
            spent_amount=50,
            is_pupillo=True,
        )

    def test_with_results_the_grid_is_the_second_tab(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'role="tablist"')
        self.assertContains(response, 'href="#arrivo"')
        self.assertContains(response, 'href="#griglia"')
        self.assertEqual(
            [o["grid_position"] for o in response.context["start_grid"]], [1, 2]
        )

    def test_the_grid_is_read_only_and_shows_the_picks(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, "data-select-driver")
        self.assertContains(response, " is-selected", count=1)
        self.assertContains(
            response, '<span class="grid-pupillo is-pupillo">★ Pupillo</span>'
        )

    def test_during_the_race_only_the_grid_is_shown(self):
        self.regular_race.entries.all().delete()
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, 'class="start-grid"')
        self.assertNotContains(response, 'role="tablist"')


class SprintResultsStartingGridTests(WeekendPagesFixture, TestCase):
    """#234: come il GP (#233), con il solo costo e senza pupillo."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_results",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.sprint_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=30,
        )

    def test_with_results_the_grid_is_the_second_tab(self):
        response = self.client.get(self.url)

        self.assertContains(response, 'href="#griglia"')
        self.assertEqual(
            [o["grid_position"] for o in response.context["start_grid"]], [1, 2]
        )
        self.assertContains(response, " is-selected", count=1)
        self.assertNotContains(response, "Classifica <strong>")
        self.assertNotContains(response, "grid-pupillo")

    def test_during_the_sprint_only_the_grid_is_shown(self):
        self.sprint_race.entries.all().delete()
        self.sprint_weekend.sprint_start = timezone.now() - timedelta(hours=1)
        self.sprint_weekend.save()

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, 'class="start-grid"')
        self.assertNotContains(response, 'role="tablist"')


class SprintResultsStateTests(WeekendPagesFixture, TestCase):
    """#192: come il GP (#191), ma la Sprint resta «in corso» per 2 ore."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_results",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.sprint_race,
            driver=Driver.objects.get(api_id="drv-smoke-2"),
            spent_amount=60,
        )

    def _sprint_started(self, ago, *, with_results=False):
        self.sprint_weekend.sprint_start = timezone.now() - ago
        self.sprint_weekend.save()
        if not with_results:
            self.sprint_race.entries.all().delete()

    def test_before_the_start_goes_back_to_the_weekend(self):
        self.sprint_race.entries.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(
            response,
            reverse(
                "weekend_details", args=[self.championship.id, self.sprint_weekend.id]
            ),
            fetch_redirect_response=False,
        )

    def test_during_the_sprint_shows_the_choice_and_race_in_progress(self):
        self._sprint_started(timedelta(hours=1, minutes=59))

        response = self.client.get(self.url)

        self.assertContains(response, "Gara in corso")
        self.assertContains(response, "Smoke2")
        self.assertNotContains(response, "Punti guadagnati")

    def test_after_two_hours_without_results_says_not_published(self):
        self._sprint_started(timedelta(hours=2, minutes=1))

        response = self.client.get(self.url)

        self.assertContains(response, "Risultati non ancora pubblicati")
        self.assertNotContains(response, "Gara in corso")

    def test_with_results_shows_the_classification(self):
        self._sprint_started(timedelta(hours=1), with_results=True)

        response = self.client.get(self.url)

        self.assertEqual(response.context["session_state"], "results")
        self.assertContains(response, "Punti guadagnati")

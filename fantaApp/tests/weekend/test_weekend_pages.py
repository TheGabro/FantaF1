from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.db import connection
from django.template import Context, Template
from django.template.loader import render_to_string
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    ChampionshipPlayer,
    Driver,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerRaceChoice,
    PlayerSprintQualifyingChoice,
    Race,
    Team,
    Weekend,
    WeekendParticipant,
)
from fantaApp.templatetags import countries
from fantaApp.tests.base import PublicChampionshipMixin, WeekendPagesFixture
from fantaApp.views import dashboard


class CancelledWeekendPagesTests(WeekendPagesFixture, TestCase):
    """#161: a cancelled Grand Prix disappears from the championship pages."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.sprint_weekend.deleted_at = timezone.now()
        self.sprint_weekend.save(update_fields=["deleted_at"])

    def test_season_pages_do_not_list_it(self):
        for name in ("championship_calendar", "championship_next_weekend"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.championship.id]))

                self.assertContains(response, "GP Regular")
                self.assertNotContains(response, "GP Sprint")

    def test_my_choices_does_not_count_it_as_skipped(self):
        past = timezone.now() - timedelta(days=30)
        Weekend.objects.update(
            sprint_qualifying_start=past, sprint_start=past, qualifying_start=past, race_start=past
        )

        response = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        self.assertEqual(response.context["skipped_weekends"], [self.regular_weekend])

    def test_weekend_page_is_not_found(self):
        response = self.client.get(
            reverse("weekend_details", args=[self.championship.id, self.sprint_weekend.id])
        )

        self.assertEqual(response.status_code, 404)


class WeekendBreadcrumbTests(WeekendPagesFixture, TestCase):
    """#63: percorso campionato › partenza › weekend › sessione sulle pagine del
    weekend; #156: il secondo livello è la pagina da cui si è partiti."""

    WEEKEND_PAGES = (
        "weekend_details",
        "sprint_race_qualifying_choice",
        "race_qualifying_choice",
        "race_qualifying_multi_choice",
        "sprint_race_choice",
        "regular_race_choice",
        "sprint_race_results",
        "regular_race_results",
        "race_qualifying_results",
    )

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        self.choice_url = reverse(
            "regular_race_choice",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.championship_url = reverse("championship_dashboard", args=[c])
        self.play_url = reverse("championship_next_weekend", args=[c])
        self.calendar_url = reverse("championship_calendar", args=[c])
        self.weekend_url = reverse("weekend_details", args=[c, self.regular_weekend.id])

    def _crumbs(self, page):
        return [(crumb["label"], crumb["url"]) for crumb in page.context["breadcrumb"]]

    def test_every_weekend_page_has_the_breadcrumb_and_no_back_link(self):
        pages = self.pages()
        for name in self.WEEKEND_PAGES:
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=pages[name]))

                self.assertContains(response, '<nav aria-label="Percorso"', count=1)
                self.assertContains(response, '<span aria-current="page"', count=1)
                self.assertNotContains(response, "← Eventi del weekend")

    def test_next_weekend_links_to_choices_and_weekend_with_from_play(self):
        response = self.client.get(self.play_url)

        self.assertContains(response, f'href="{self.choice_url}?from=play"')
        self.assertContains(response, f'href="{self.weekend_url}?from=play"')

    def test_from_play_goes_straight_back_to_the_next_weekend_even_after_saving(self):
        page = self.client.get(f"{self.choice_url}?from=play")
        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Prossimo weekend", self.play_url),
                ("Gran Premio", None),
            ],
        )

        drivers = [grid.driver_id for grid in self.regular_race.starting_grid.all()]
        response = self.client.post(
            f"{self.choice_url}?from=play",
            {"drivers": drivers, "pupillo_driver_id": drivers[0]},
        )

        self.assertRedirects(
            response, f"{self.choice_url}?from=play", fetch_redirect_response=False
        )
        self.assertEqual(self.regular_race.playerracechoice_set.count(), 2)

    def test_otherwise_goes_through_the_calendar(self):
        page = self.client.get(self.choice_url)

        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Calendario gare", self.calendar_url),
                ("R1 GP Regular", self.weekend_url),
                ("Gran Premio", None),
            ],
        )

    def test_unknown_from_is_ignored(self):
        page = self.client.get(f"{self.choice_url}?from=https://example.com")

        self.assertEqual(self._crumbs(page)[1], ("Calendario gare", self.calendar_url))
        self.assertNotContains(page, "example.com")

    def test_weekend_page_keeps_the_origin_in_its_links(self):
        # Qualifiche iniziate: «Risultati» sulla loro riga (#284), «Scegli» sul GP.
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

        page = self.client.get(f"{self.weekend_url}?from=play")

        self.assertEqual(
            self._crumbs(page),
            [
                ("Smoke Cup 2026", self.championship_url),
                ("Prossimo weekend", self.play_url),
                ("R1 GP Regular", None),
            ],
        )
        self.assertContains(page, f'href="{self.choice_url}?from=play"')
        results_url = reverse(
            "race_qualifying_results",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )
        self.assertContains(page, f'href="{results_url}?from=play"')


class WeekendTeamColourTests(WeekendPagesFixture, TestCase):
    """#82: colore ed etichetta del pilota vengono dalla scuderia del weekend
    (WeekendParticipant), non da quella di inizio stagione (Driver.team)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        # Nel weekend regular il pilota 2 corre per un'altra scuderia (come Lawson
        # in Red Bull in Olanda); nel weekend sprint torna nella sua.
        self.loan_team = Team.objects.create(
            name="Alfa Prestito",
            short_name="PRS",
            api_id="team-loan",
            nationality="IT",
        )
        self.moved = Driver.objects.get(api_id="drv-smoke-2")
        self.season_team = self.moved.team
        WeekendParticipant.objects.filter(
            weekend=self.regular_weekend, driver=self.moved
        ).update(team=self.loan_team)

    def _get(self, name, weekend, event):
        return self.client.get(
            reverse(name, args=[self.championship.id, weekend.id, event.id])
        )

    def test_race_results_use_the_team_of_that_weekend(self):
        regular = self._get(
            "regular_race_results", self.regular_weekend, self.regular_race
        )
        sprint = self._get("sprint_race_results", self.sprint_weekend, self.sprint_race)

        self.assertContains(regular, 'class="team-prs"')
        self.assertNotContains(sprint, "team-prs")

    def test_race_choice_uses_the_team_of_that_weekend(self):
        response = self._get(
            "regular_race_choice", self.regular_weekend, self.regular_race
        )

        self.assertContains(response, 'data-driver-team-slug="prs"')

    def test_qualifying_picker_groups_the_driver_under_the_weekend_team(self):
        response = self._get(
            "race_qualifying_choice", self.regular_weekend, self.regular_qualifying
        )

        html = response.content.decode()
        loan_group = html.split('team-group team-prs">', 1)[1].split("</section>")[0]
        self.assertIn("Smoke2", loan_group)
        self.assertNotIn("Smoke1", loan_group)

    def test_my_choices_use_the_team_of_each_weekend(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        for race in (self.regular_race, self.sprint_race):
            PlayerRaceChoice.objects.create(
                player=player, race=race, driver=self.moved, spent_amount=10
            )

        response = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        self.assertContains(response, "team-chip team-prs", count=1)
        self.assertContains(response, "team-chip team-smk", count=1)

    def test_the_season_team_is_not_changed(self):
        self._get("regular_race_results", self.regular_weekend, self.regular_race)
        self._get(
            "race_qualifying_choice", self.regular_weekend, self.regular_qualifying
        )

        self.moved.refresh_from_db()
        self.assertEqual(self.moved.team, self.season_team)


class SecondaryElementsColourTests(WeekendPagesFixture, TestCase):
    """#361: il rosso del tema resta a navigazione, marchio, errori e avvisi; link
    secondari, colonna ordinata e numeri informativi prendono il colore del testo.
    «Spendibili ora» resta verde anche a zero, per chi non può più scegliere."""

    SECONDARY_LINK = 'class="underline underline-offset-2 hover:text-accent"'

    def setUp(self):
        super().setUp()
        self.player = ChampionshipPlayer.objects.get(user=self.user)

    def test_spendable_now_stays_green_at_zero_for_who_cannot_choose(self):
        other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        self.player.available_credit = -20
        self.player.last_outbrake_race = other_race
        self.player.save(update_fields=["available_credit", "last_outbrake_race"])
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        self.assertContains(response, "Non puoi più scegliere le gare")
        self.assertContains(response, '<p class="stat-value text-ok">0</p>')

    def test_text_links_are_underlined_not_red(self):
        for name in ("game_faq", "terms", "privacy"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, self.SECONDARY_LINK)
                # Il logo «Fanta F1» resta rosso: niente link rossi
                self.assertNotRegex(
                    response.content.decode(), r'<a [^>]*class="text-accent"'
                )

    def test_login_and_register_cross_links(self):
        response = self.client.get(reverse("login"))
        self.assertContains(
            response,
            'class="font-semibold underline underline-offset-2 hover:text-accent">'
            "Registrati</a>",
        )
        self.assertNotContains(response, "text-accent hover:underline")

    def test_the_sorted_column_is_not_red(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()
        self.client.force_login(self.user)
        url = reverse(
            "regular_race_all_choices",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )

        response = self.client.get(f"{url}?sort=name")

        self.assertContains(response, 'class="hover:text-accent text-ink"')
        self.assertNotContains(response, 'class="hover:text-accent text-accent"')

    def test_tables_shade_the_picked_driver_row_instead_of_red_text(self):
        team = SimpleNamespace(short_name="Ferrari")
        results = [
            SimpleNamespace(
                driver_id=driver_id,
                driver=SimpleNamespace(first_name="Nome", last_name=name, team=team),
                position=position,
                position_delta=0,
                starting_grid=position,
                points=points,
            )
            for driver_id, name, position, points in (
                (1, "Primo", 1, 25),
                (2, "Scelto", 2, 18),
            )
        ]

        html = render_to_string(
            "fantaApp/_race_classification.html",
            {"results": results, "selected_driver_ids": [2]},
        )

        # P1 in the normal text colour, the picked driver on a shaded row
        self.assertNotIn("bg-accent-strong", html)
        self.assertIn('<tr class="row-selected">', html)
        self.assertEqual(html.count("row-selected"), 1)
        self.assertNotIn("text-accent", html)
        self.assertIn('<span class="badge-muted ml-1">Tuo</span>', html)

    def test_standings_shade_the_own_row(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_league_standings", args=[self.championship.id])
        )

        self.assertContains(response, 'class="row-me"', count=1)
        self.assertContains(response, '<span class="badge-muted ml-2">Tu</span>')
        self.assertNotContains(response, "badge-accent ml-2")


class CountryFlagsTests(WeekendPagesFixture, TestCase):
    """#132: la bandiera del paese del GP al posto del badge «R1…R24», col nome
    del paese in italiano; per un paese senza bandiera resta il badge."""

    # Circuit.country dei calendari 2025 e 2026, come li salva l'import.
    CALENDAR_COUNTRIES = [
        "Australia", "Austria", "Azerbaijan", "Bahrain", "Belgium", "Brazil",
        "Canada", "China", "Hungary", "Italy", "Japan", "Malaysia", "Mexico", "Monaco",
        "Netherlands", "Qatar", "Saudi Arabia", "Singapore", "Spain", "UAE",
        "UK", "USA",
    ]  # fmt: skip

    def _flag(self, weekend, size=""):
        return Template("{% load countries %}{% weekend_flag weekend size %}").render(
            Context({"weekend": weekend, "size": size})
        )

    def test_every_calendar_country_has_a_flag(self):
        for name in self.CALENDAR_COUNTRIES:
            code, italian = countries.country(name)
            self.assertIsNotNone(code, name)
            self.assertIsNotNone(finders.find(f"fantaApp/img/flags/{code}.svg"), name)
            self.assertNotEqual(italian, "", name)

    def test_flag_with_the_italian_name(self):
        html = self._flag(self.regular_weekend, "xl")

        self.assertIn('alt="Italia"', html)
        self.assertIn("fantaApp/img/flags/it.svg", html)
        self.assertNotIn("pos-badge", html)

    def test_unknown_country_keeps_the_round_badge(self):
        self.regular_weekend.circuit.country = "Atlantide"

        html = self._flag(self.regular_weekend)

        self.assertIn("pos-badge", html)
        self.assertIn("R1", html)
        self.assertNotIn("<img", html)

    def test_grand_prix_held_in_another_country(self):
        # #280: nel 2026 il GP del Bahrein si corre a Sepang, in Malesia.
        self.regular_weekend.event_name = "Bahrain Grand Prix in Malaysia"
        self.regular_weekend.circuit.country = "Malaysia"

        html = self._flag(self.regular_weekend)

        self.assertIn('alt="Bahrein"', html)
        self.assertIn("fantaApp/img/flags/bh.svg", html)
        self.assertEqual(countries.country_it("Malaysia"), "Malesia")

    def test_italian_country_names(self):
        self.assertEqual(countries.country_it("UK"), "Regno Unito")
        self.assertEqual(countries.country_it("USA"), "Stati Uniti")
        self.assertEqual(countries.country_it("Atlantide"), "Atlantide")

    def test_weekend_page(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                "weekend_details",
                args=[self.championship.id, self.regular_weekend.id],
            )
        )

        self.assertContains(response, 'alt="Italia"')
        self.assertContains(response, "Round 1 · Monza · Italia")


class WeekendDetailSessionsTests(PublicChampionshipMixin, WeekendPagesFixture, TestCase):
    """#61: pagina del weekend con orario, stato della scelta e un solo pulsante
    per sessione, secondo lo stato, come Prossimo weekend (#193)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        rw, sw = self.regular_weekend.id, self.sprint_weekend.id
        self.url = reverse("weekend_details", args=[c, rw])
        self.sprint_url = reverse("weekend_details", args=[c, sw])
        self.race_choice_url = reverse(
            "regular_race_choice", args=[c, rw, self.regular_race.id]
        )
        self.qualifying_choice_url = reverse(
            "race_qualifying_choice", args=[c, rw, self.regular_qualifying.id]
        )
        self.qualifying_results_url = reverse(
            "race_qualifying_results", args=[c, rw, self.regular_qualifying.id]
        )

    def _start_qualifying(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(hours=1)
        self.regular_weekend.save()

    def test_open_sessions_lead_to_the_choice(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.race_choice_url}"')
        self.assertContains(response, "Da scegliere")

    def test_a_saved_choice_can_be_changed(self):
        PlayerRaceChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=10,
        )

        response = self.client.get(self.url)

        self.assertContains(response, "✓ Scelta effettuata")
        self.assertContains(response, "Modifica")

    def test_without_the_grid_the_choice_is_switched_off(self):
        self.regular_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.race_choice_url}"')
        self.assertContains(response, "griglia non ancora disponibile")
        self.assertContains(response, 'aria-disabled="true"')

    def test_started_sessions_lead_to_the_results(self):
        self._start_qualifying()

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')
        self.assertNotContains(response, f'href="{self.qualifying_choice_url}"')
        self.assertContains(response, "Scelte chiuse")
        # Il GP del weekend è ancora da scegliere.
        self.assertContains(response, f'href="{self.race_choice_url}"')

    def test_non_players_see_the_results_but_not_the_choices(self):
        self._start_qualifying()
        self.client.force_login(self.outsider)

        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')
        self.assertNotContains(response, "Scegli")
        self.assertNotContains(response, "Scelte chiuse")

    def test_links_keep_the_way_back_to_next_weekend(self):
        self._start_qualifying()

        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(response, f'href="{self.qualifying_results_url}?from=play"')
        self.assertContains(response, f'href="{self.race_choice_url}?from=play"')

    def test_queries_do_not_grow_with_the_sessions(self):
        # Il weekend regular ha 2 sessioni, quello sprint 4.
        with CaptureQueriesContext(connection) as regular:
            self.client.get(self.url)
        with CaptureQueriesContext(connection) as sprint:
            self.client.get(self.sprint_url)

        self.assertEqual(len(regular.captured_queries), len(sprint.captured_queries))


class DynamicTextsTests(WeekendPagesFixture, TestCase):
    """#101: i testi con un numero si scrivono per intero al singolare e al
    plurale, verificati con 0, 1 e 2 o più elementi."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.drivers = list(Driver.objects.filter(api_id__startswith="drv-smoke"))

    def _other_player(self, championship, username="secondo"):
        user = get_user_model().objects.create_user(
            username=username, email=f"{username}@example.com", password="pw123456!"
        )
        return ChampionshipPlayer.objects.create(
            user=user,
            championship=championship,
            league=championship.leagues.first(),
            player_name=username,
        )

    def _choose_all_but_the_sprint_weekend_gp(self):
        d1, d2 = self.drivers
        for driver in (d1, d2):
            PlayerRaceChoice.objects.create(
                player=self.player,
                race=self.regular_race,
                driver=driver,
                spent_amount=10,
            )
        PlayerQualifyingChoice.objects.create(
            player=self.player, qualifying=self.regular_qualifying, driver=d1
        )
        PlayerSprintQualifyingChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_qualifying,
            driver=d1,
            selection_slot="sq1",
        )
        PlayerRaceChoice.objects.create(
            player=self.player, race=self.sprint_race, driver=d1, spent_amount=10
        )
        PlayerQualifyingMultiChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_weekend_qualifying,
            driver=d1,
            selection_slot="q1_pass",
        )

    def test_next_weekend_choices_to_make(self):
        url = reverse("championship_next_weekend", args=[self.championship.id])

        page = self.client.get(url)
        self.assertContains(page, "2 scelte da fare")
        self.assertContains(page, "6 scelte aperte in tutto")

        PlayerQualifyingChoice.objects.create(
            player=self.player,
            qualifying=self.regular_qualifying,
            driver=self.drivers[0],
        )
        page = self.client.get(url)
        self.assertContains(page, "1 scelta da fare")
        self.assertContains(page, "5 scelte aperte in tutto")

    def test_one_choice_left_in_the_other_weekends(self):
        self._choose_all_but_the_sprint_weekend_gp()

        page = self.client.get(
            reverse("championship_next_weekend", args=[self.championship.id])
        )

        self.assertContains(page, "1 scelta aperta in tutto")
        self.assertNotContains(page, "scelte da fare")

    def test_players_in_the_standings(self):
        url = reverse("championship_general_standings", args=[self.championship.id])

        self.assertContains(self.client.get(url), "1 giocatore<")
        self._other_player(self.championship)
        self.assertContains(self.client.get(url), "2 giocatori<")

    def test_players_on_the_join_page(self):
        url = reverse("join_championship", args=[self.open_championship.id])

        self.assertContains(self.client.get(url), "0 giocatori")
        self._other_player(self.open_championship)
        page = self.client.get(url)
        self.assertContains(page, "1 giocatore")
        self.assertNotContains(page, "1 giocatori")
        self.assertContains(page, "Iscrizione al campionato")

    def test_weekends_not_played(self):
        past = timezone.now() - timedelta(days=1)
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
        url = reverse("championship_my_choices", args=[self.championship.id])

        self.assertContains(self.client.get(url), "2 weekend non giocati")
        PlayerRaceChoice.objects.create(
            player=self.player,
            race=self.regular_race,
            driver=self.drivers[0],
            spent_amount=10,
        )
        self.assertContains(self.client.get(url), "1 weekend non giocato")

    def test_season_legend_races(self):
        def description(term, total, remaining):
            legend = dashboard._season_standings_legend(total, remaining)
            return next(item["description"] for item in legend if item["term"] == term)

        self.assertIn("le 2 gare ancora", description("Budget/gara", 24, 2))
        self.assertIn("l'unica gara ancora", description("Budget/gara", 24, 1))
        self.assertIn("Non disponibile", description("Budget/gara", 24, 0))
        self.assertIn("alle 24 gare", description("Proiezione", 24, 0))
        self.assertIn("all'unica gara", description("Proiezione", 1, 0))

    def test_pupillo_streak(self):
        def title(streak):
            option = SimpleNamespace(
                driver=self.drivers[0],
                previous_pupillo_streak=streak,
                over_budget=False,
                grid_position=1,
                cost=10,
            )
            return render_to_string(
                "fantaApp/_start_grid.html",
                {"driver_options": [option], "with_pupillo": True},
            )

        self.assertIn('title="Pupillo nella gara precedente"', title(1))
        self.assertIn('title="Pupillo da 3 gare consecutive"', title(3))
        self.assertNotIn('title="Pupillo', title(0))

    def test_my_choices_slot_names_in_italian(self):
        self._choose_all_but_the_sprint_weekend_gp()

        page = self.client.get(
            reverse("championship_my_choices", args=[self.championship.id])
        )

        # #381: the Sprint qualifying turns by their positions
        self.assertContains(page, "P17 o oltre")
        self.assertNotContains(page, "eliminato")
        self.assertContains(page, "Passano il Q1")
        self.assertNotContains(page, "Out in SQ1")
        self.assertNotContains(page, "Pass Q1")

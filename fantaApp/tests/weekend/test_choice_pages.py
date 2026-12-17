from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipPlayer,
    Circuit,
    Driver,
    League,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerRaceChoice,
    PlayerSprintQualifyingChoice,
    Qualifying,
    Race,
    Team,
    Weekend,
    WeekendParticipant,
)
from fantaApp.services import rules
from fantaApp.tests.base import WeekendPagesFixture
from fantaApp.views import weekend as weekend_views


class RegularQualifyingPickerTests(TestCase):
    """La griglia della qualifica regular segue il roster del weekend e il
    limite di scelte per scuderia definiti dal backend."""

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="pole-hunter",
            email="pole@example.com",
            password="password123",
        )
        self.client.force_login(self.user)

        self.championship = Championship.objects.create(name="Pole Cup", year=2026)
        league = League.objects.create(championship=self.championship, name="Lega")
        self.player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=league,
            player_name="Pole Hunter",
        )

        circuit = Circuit.objects.create(
            name="Imola", country="Italy", location="Imola", api_id="circuit-imola"
        )
        self.full_team = Team.objects.create(
            name="Scuderia Piena",
            short_name="SPI",
            api_id="team-full",
            nationality="IT",
        )
        other_team = Team.objects.create(
            name="Scuderia Libera",
            short_name="SLI",
            api_id="team-free",
            nationality="IT",
        )

        def driver(code, number, team):
            return Driver.objects.create(
                first_name=code,
                last_name=f"Pilota{code}",
                number=number,
                short_name=code,
                team=team,
                season=2026,
                api_id=f"drv-{code.lower()}",
            )

        used_1 = driver("US1", 1, self.full_team)
        used_2 = driver("US2", 2, self.full_team)
        self.third_seat = driver("TRD", 3, self.full_team)
        self.free_driver = driver("FRE", 4, other_team)
        self.not_racing = driver("RES", 5, other_team)

        # Due qualifiche già giocate con i due titolari della scuderia piena
        for round_number, used in ((1, used_1), (2, used_2)):
            past_weekend = Weekend.objects.create(
                circuit=circuit,
                event_name=f"GP {round_number}",
                round_number=round_number,
                season=2026,
                weekend_type="regular",
            )
            PlayerQualifyingChoice.objects.create(
                player=self.player,
                qualifying=Qualifying.objects.create(
                    weekend=past_weekend, type="regular"
                ),
                driver=used,
            )

        self.weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Imola",
            round_number=3,
            season=2026,
            weekend_type="regular",
            qualifying_start=timezone.now() + timedelta(days=1),
        )
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        for racing in (self.third_seat, self.free_driver):
            WeekendParticipant.objects.create(
                weekend=self.weekend, driver=racing, team=racing.team
            )

        self.url = reverse(
            "race_qualifying_choice",
            args=[self.championship.id, self.weekend.id, self.qualifying.id],
        )

    def test_grid_shows_only_weekend_participants(self):
        response = self.client.get(self.url)

        drivers = response.context["drivers"]
        self.assertEqual(
            {d.id for d in drivers}, {self.third_seat.id, self.free_driver.id}
        )
        self.assertNotContains(response, "PilotaRES")

    def test_driver_of_a_team_at_the_limit_is_locked_with_the_reason(self):
        response = self.client.get(self.url)

        drivers = {d.id: d for d in response.context["drivers"]}
        self.assertEqual(
            drivers[self.third_seat.id].locked_reason, "scuderia già scelta 2 volte"
        )
        self.assertIsNone(drivers[self.free_driver.id].locked_reason)
        self.assertContains(response, "al massimo 2 volte")

    def test_post_refuses_a_driver_of_a_team_at_the_limit(self):
        self.client.post(self.url, {"driver": self.third_seat.id})

        self.assertFalse(
            PlayerQualifyingChoice.objects.filter(
                player=self.player, qualifying=self.qualifying
            ).exists()
        )

    def test_post_accepts_a_participant_of_a_free_team(self):
        self.client.post(self.url, {"driver": self.free_driver.id})

        choice = PlayerQualifyingChoice.objects.get(
            player=self.player, qualifying=self.qualifying
        )
        self.assertEqual(choice.driver, self.free_driver)


class GrandPrixChoiceAccessTests(WeekendPagesFixture, TestCase):
    """Scelta del GP: dopo il via porta ai risultati (#184), senza griglia
    rimanda al weekend (#189), ha il pulsante dei risultati della qualifica (#198)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id
        self.url = reverse("regular_race_choice", args=[c, w, self.regular_race.id])
        self.results_url = reverse(
            "regular_race_results", args=[c, w, self.regular_race.id]
        )
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.qualifying_results_url = reverse(
            "race_qualifying_results", args=[c, w, self.regular_qualifying.id]
        )

    def _start_race(self):
        self.regular_weekend.race_start = timezone.now() - timedelta(minutes=5)
        self.regular_weekend.save()

    def test_after_the_start_goes_to_the_results(self):
        self._start_race()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start_race()
        drivers = [grid.driver_id for grid in self.regular_race.starting_grid.all()]

        response = self.client.post(
            self.url, {"drivers": drivers, "pupillo_driver_id": drivers[0]}
        )

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(self.regular_race.playerracechoice_set.exists())

    def test_without_the_grid_goes_back_to_the_weekend(self):
        self.regular_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(response, self.weekend_url, fetch_redirect_response=False)
        self.assertIn(
            "non è ancora disponibile",
            str(list(messages.get_messages(response.wsgi_request))[0]),
        )

    def test_links_to_the_qualifying_results(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.qualifying_results_url}"')

    def test_qualifying_results_button_is_greyed_out_without_results(self):
        self.regular_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.qualifying_results_url}"')
        self.assertContains(response, 'aria-disabled="true"')


class SprintChoiceAccessTests(WeekendPagesFixture, TestCase):
    """Scelta della Sprint: dopo il via porta ai risultati (#185), senza griglia
    rimanda al weekend (#190), ha il pulsante dei risultati delle Qualifiche
    Sprint (#199)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.sprint_weekend.id
        self.url = reverse("sprint_race_choice", args=[c, w, self.sprint_race.id])
        self.results_url = reverse(
            "sprint_race_results", args=[c, w, self.sprint_race.id]
        )
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.sprint_qualifying_results_url = reverse(
            "sprint_race_qualifying_results", args=[c, w, self.sprint_qualifying.id]
        )

    def test_links_to_the_sprint_qualifying_results(self):
        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(
            response, f'href="{self.sprint_qualifying_results_url}?from=play"'
        )
        self.assertContains(response, "Risultati Qualifiche Sprint")

    def test_sprint_qualifying_results_button_is_greyed_out_without_results(self):
        self.sprint_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_qualifying_results_url}')
        self.assertContains(response, 'aria-disabled="true"')
        self.assertContains(response, "Risultati Qualifiche Sprint")

    def _start_sprint(self):
        self.sprint_weekend.sprint_start = timezone.now() - timedelta(minutes=5)
        self.sprint_weekend.save()

    def test_opens_while_you_can_choose(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_after_the_start_goes_to_the_results(self):
        self._start_sprint()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start_sprint()
        driver = self.sprint_race.starting_grid.first().driver_id

        response = self.client.post(self.url, {"drivers": [driver]})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(self.sprint_race.playerracechoice_set.exists())

    def test_without_the_grid_goes_back_to_the_weekend(self):
        self.sprint_race.starting_grid.all().delete()

        response = self.client.get(self.url)

        self.assertRedirects(response, self.weekend_url, fetch_redirect_response=False)

    def test_page_asks_to_confirm_the_last_outbrake(self):
        """#341: race-choice.js gets the real balance and turns the dialog on."""
        player = ChampionshipPlayer.objects.get(user=self.user, championship=self.championship)
        player.available_credit = 12
        player.save(update_fields=["available_credit"])

        response = self.client.get(self.url)

        self.assertContains(response, 'data-balance="12"')
        # The summary shows the real balance, not the margin of the last outbrake
        self.assertContains(response, '<dd class="font-bold">12 FM</dd>')
        self.assertContains(response, 'data-last-outbrake-available="true"')
        self.assertContains(response, 'data-confirm-skip="true"')
        self.assertContains(response, 'id="confirm-dialog"')

    def test_no_confirmation_once_the_last_outbrake_is_used(self):
        player = ChampionshipPlayer.objects.get(user=self.user, championship=self.championship)
        player.last_outbrake_race = self.regular_race
        player.save(update_fields=["last_outbrake_race"])

        response = self.client.get(self.url)

        self.assertContains(response, 'data-last-outbrake-available="false"')


class GrandPrixStartingGridTests(WeekendPagesFixture, TestCase):
    """#182: i piloti del GP si scelgono da una griglia di partenza, non da una tabella."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "regular_race_choice",
            args=[self.championship.id, self.regular_weekend.id, self.regular_race.id],
        )

    def test_drivers_follow_the_starting_grid_with_their_costs(self):
        response = self.client.get(self.url)

        html = response.content.decode()
        self.assertNotIn("<table", html)
        self.assertIn('class="start-grid"', html)
        self.assertLess(html.index("Smoke1"), html.index("Smoke2"))
        for option in response.context["driver_options"]:
            with self.subTest(position=option["grid_position"]):
                self.assertIn(f"P{option['grid_position']}</span>", html)
                self.assertIn(f"Griglia <strong>{option['grid_cost']}</strong>", html)
                self.assertIn(
                    f"Classifica <strong>{option['standings_cost']}</strong>", html
                )

    def test_every_slot_is_a_button_with_its_pupillo_star(self):
        response = self.client.get(self.url)

        self.assertContains(
            response, 'data-select-driver aria-pressed="false"', count=2
        )
        self.assertContains(response, "data-set-pupillo=", count=2)

    def test_drivers_beyond_the_budget_are_switched_off(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        player.available_credit = 0
        player.save()

        response = self.client.get(self.url)

        expensive = [o for o in response.context["driver_options"] if o["cost"] > 0]
        self.assertTrue(expensive)
        self.assertTrue(all(o["over_budget"] for o in expensive))
        self.assertContains(response, 'data-over-budget="true"')
        self.assertContains(response, "fuori budget")


class SprintStartingGridTests(WeekendPagesFixture, TestCase):
    """#183: il pilota della Sprint si sceglie dalla griglia di partenza, con il
    solo costo e senza pupillo."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_choice",
            args=[self.championship.id, self.sprint_weekend.id, self.sprint_race.id],
        )

    def test_drivers_follow_the_starting_grid_with_one_cost(self):
        response = self.client.get(self.url)

        html = response.content.decode()
        self.assertNotIn("<table", html)
        self.assertIn('class="start-grid"', html)
        self.assertLess(html.index("Smoke1"), html.index("Smoke2"))
        self.assertNotIn("Classifica <strong>", html)
        self.assertIn("Scuderia Smoke", html)
        self.assertContains(
            response, 'data-select-driver aria-pressed="false"', count=2
        )
        self.assertNotContains(response, "data-set-pupillo=")

    def test_the_sprint_qualifying_discount_reaches_the_summary(self):
        response = self.client.get(self.url)

        discount = response.context["sprint_qualifying_bonus"]["credit_discount"]
        self.assertContains(
            response, f'data-qualifying-bonus-credit-discount="{discount}"'
        )

    def test_drivers_beyond_the_budget_are_switched_off(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        player.available_credit = 0
        player.save()

        response = self.client.get(self.url)

        expensive = [o for o in response.context["driver_options"] if o["cost"] > 0]
        self.assertTrue(expensive)
        self.assertTrue(all(o["over_budget"] for o in expensive))
        self.assertContains(response, "fuori budget")


class RaceChoiceSummaryTests(WeekendPagesFixture, TestCase):
    """#355: il riquadro delle scelte di GP e Sprint va dai fantamilioni
    disponibili ai rimanenti, senza il badge accanto al titolo. #359: la riga
    dello sconto pupillo parte nascosta, la mostra race-choice.js."""

    GP_ROWS = [
        "Fantamilioni disponibili",
        "Costo dei 2 piloti",
        "Sconto qualifica",
        "Sconto pupillo",
        "Totale speso",
        "Rimanenti dopo la scelta",
    ]
    SPRINT_ROWS = [
        "Fantamilioni disponibili",
        "Costo del pilota",
        "Sconto Qualifiche Sprint",
        "Totale speso",
        "Rimanenti dopo la scelta",
    ]

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c = self.championship.id
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.player.available_credit = 80
        self.player.save(update_fields=["available_credit"])
        self.gp_url = reverse(
            "regular_race_choice",
            args=[c, self.regular_weekend.id, self.regular_race.id],
        )
        self.sprint_url = reverse(
            "sprint_race_choice", args=[c, self.sprint_weekend.id, self.sprint_race.id]
        )

    def _summary(self, url):
        html = self.client.get(url).content.decode()
        return html[html.index('id="selected-drivers-list"') :]

    def test_rows_follow_the_agreed_order(self):
        for url, rows in (
            (self.gp_url, self.GP_ROWS),
            (self.sprint_url, self.SPRINT_ROWS),
        ):
            with self.subTest(url=url):
                summary = self._summary(url)
                positions = [summary.index(row) for row in rows]
                self.assertEqual(positions, sorted(positions))
                self.assertIn('<dd class="font-bold">80 FM</dd>', summary)
                self.assertIn(
                    '<span id="selected-remaining-credit">80</span> FM', summary
                )
                self.assertIn("I fantamilioni si scalano alla partenza.", summary)

    def test_the_balance_badge_left_the_title(self):
        for url in (self.gp_url, self.sprint_url):
            with self.subTest(url=url):
                self.assertNotContains(
                    self.client.get(url), "Fantamilioni disponibili:"
                )

    def test_reserved_credit_is_explained_under_the_balance(self):
        other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")
        PlayerRaceChoice.objects.create(
            player=self.player,
            race=other_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=15,
        )

        summary = self._summary(self.gp_url)

        self.assertIn('<dd class="font-bold">65 FM</dd>', summary)
        self.assertIn("Già tolti i 15 FM prenotati su gare future.", summary)

    def test_the_pupillo_discount_row_starts_hidden(self):
        self.assertContains(
            self.client.get(self.gp_url),
            '<div id="selected-pupillo-discount-row" class="flex justify-between" hidden>',
        )


class LastOutbrakePagesTests(WeekendPagesFixture, TestCase):
    """#342: le pagine leggono dal servizio (#341) chi può ancora scegliere le
    gare. Tre casi: sopra zero, ultima staccata, a zero o sotto dopo l'ultima
    staccata (o sotto −30). Le qualifiche restano sempre aperte."""

    LOCKED_AFTER_OUTBRAKE = "ultima staccata già usata e fantamilioni a zero o sotto"
    LOCKED_BELOW_LIMIT = f"sotto −{-rules.MIN_CREDIT} fantamilioni"
    AVAILABLE = 'tracking-tight text-accent">Ultima staccata</span>: disponibile'
    USED = 'tracking-tight text-accent">ultima staccata</span> usata'

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w = self.championship.id, self.regular_weekend.id
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.next_weekend_url = reverse("championship_next_weekend", args=[c])
        self.weekend_url = reverse("weekend_details", args=[c, w])
        self.gp_url = reverse("regular_race_choice", args=[c, w, self.regular_race.id])
        self.sprint_url = reverse(
            "sprint_race_choice", args=[c, self.sprint_weekend.id, self.sprint_race.id]
        )
        self.qualifying_url = reverse(
            "race_qualifying_choice", args=[c, w, self.regular_qualifying.id]
        )
        # Una gara diversa da quelle delle pagine provate: lì l'ultima staccata
        # è «già usata»
        self.other_race = Race.objects.get(weekend=self.sprint_weekend, type="regular")

    def _set_credit(self, credit, last_outbrake_race=None):
        self.player.available_credit = credit
        self.player.last_outbrake_race = last_outbrake_race
        self.player.save(update_fields=["available_credit", "last_outbrake_race"])

    def _choose_gp(self, spent_amount):
        for driver in Driver.objects.filter(api_id__startswith="drv-smoke-"):
            PlayerRaceChoice.objects.create(
                player=self.player,
                race=self.regular_race,
                driver=driver,
                spent_amount=spent_amount,
            )

    def _assert_can_choose(self):
        response = self.client.get(self.next_weekend_url)
        self.assertContains(response, f'href="{self.gp_url}?from=play"')
        self.assertNotContains(response, "Non puoi più scegliere le gare")
        # Qualifiche e Gran Premio, tutte e due da fare
        self.assertEqual(response.context["play_pending"], 2)
        self.assertContains(self.client.get(self.gp_url), 'data-locked="false"')

    def _assert_locked(self, reason):
        response = self.client.get(self.next_weekend_url)
        self.assertNotContains(response, f'href="{self.gp_url}?from=play"')
        self.assertContains(
            response,
            f"Non puoi più scegliere le gare: {reason}. Le qualifiche puoi ancora sceglierle.",
        )
        self.assertContains(
            response,
            f'aria-disabled="true" title="Non puoi più scegliere le gare: {reason}"',
        )
        # Le qualifiche restano aperte e sono l'unica scelta da fare
        self.assertContains(response, f'href="{self.qualifying_url}?from=play"')
        self.assertEqual(response.context["play_pending"], 1)

        weekend = self.client.get(self.weekend_url)
        self.assertNotContains(weekend, f'href="{self.gp_url}"')
        self.assertContains(weekend, f"Non puoi più scegliere le gare: {reason}.")
        self.assertContains(weekend, f'href="{self.qualifying_url}"')

        for url in (self.gp_url, self.sprint_url):
            with self.subTest(url=url):
                page = self.client.get(url)
                self.assertContains(page, 'data-locked="true"')
                self.assertContains(
                    page, f"<strong>Non puoi più scegliere le gare:</strong> {reason}."
                )
                self.assertContains(
                    page,
                    f'disabled title="Non puoi più scegliere le gare: {reason}"',
                    count=2,
                )
                # Il motivo è nell'avviso: niente «fuori budget» sulle caselle
                self.assertNotContains(page, "fuori budget")

    # ── Sopra zero ───────────────────────────────────────────────────────
    def test_above_zero_choices_are_open_and_the_last_outbrake_is_available(self):
        self._assert_can_choose()
        self.assertContains(self.client.get(self.next_weekend_url), self.AVAILABLE)
        self.assertContains(
            self.client.get(
                reverse("championship_my_choices", args=[self.championship.id])
            ),
            self.AVAILABLE,
        )

    # ── Ultima staccata ──────────────────────────────────────────────────
    def test_negative_for_a_penalty_can_still_use_the_last_outbrake(self):
        self._set_credit(-10)

        self._assert_can_choose()

    def test_the_last_outbrake_race_can_still_be_changed(self):
        # Scelta del GP che porta a −20: è questa gara a usare l'ultima staccata
        self._set_credit(20, last_outbrake_race=self.regular_race)
        self._choose_gp(20)

        response = self.client.get(self.next_weekend_url)

        self.assertContains(response, f'href="{self.gp_url}?from=play"')
        self.assertNotContains(response, "Non puoi più scegliere le gare")
        self.assertContains(response, self.USED)
        self.assertContains(self.client.get(self.gp_url), 'data-locked="false"')

    def test_used_last_outbrake_badge_in_the_standings(self):
        self._set_credit(-20, last_outbrake_race=self.other_race)
        c = self.championship.id

        for name in (
            "championship_general_standings",
            "championship_league_standings",
            "championship_sprint_standings",
        ):
            with self.subTest(name=name):
                response = self.client.get(reverse(name, args=[c]))
                self.assertContains(response, self.USED)
                # Sotto 640 px sotto il nome, da 640 in su accanto
                self.assertContains(
                    response, '<span class="mt-1 block sm:mt-0 sm:ml-2 sm:inline">'
                )
        # Nelle qualifiche si sceglie ancora: lì il badge non c'è
        self.assertNotContains(
            self.client.get(reverse("championship_qualifying_standings", args=[c])),
            self.USED,
        )

    def test_no_badge_while_the_last_outbrake_is_available(self):
        response = self.client.get(
            reverse("championship_general_standings", args=[self.championship.id])
        )

        self.assertNotContains(response, self.USED)

    # ── A zero o sotto ───────────────────────────────────────────────────
    def test_at_zero_after_the_last_outbrake_races_are_locked(self):
        self._set_credit(0, last_outbrake_race=self.other_race)

        self._assert_locked(self.LOCKED_AFTER_OUTBRAKE)
        self.assertContains(self.client.get(self.next_weekend_url), self.USED)

    def test_below_the_limit_races_are_locked(self):
        self._set_credit(rules.MIN_CREDIT - 1)

        self._assert_locked(self.LOCKED_BELOW_LIMIT)
        self.assertContains(self.client.get(self.next_weekend_url), self.AVAILABLE)

    def test_a_locked_race_already_chosen_shows_modifica_switched_off(self):
        # Ultima staccata usata altrove e zero senza il GP: la scelta del GP
        # resta, ma non si cambia più
        self._set_credit(0, last_outbrake_race=self.other_race)
        self._choose_gp(5)

        response = self.client.get(self.next_weekend_url)

        self.assertContains(
            response,
            f'aria-disabled="true" title="Non puoi più scegliere le gare: '
            f'{self.LOCKED_AFTER_OUTBRAKE}">Modifica</span>',
        )
        self.assertContains(response, "✓ Scelta effettuata")

    def test_queries_do_not_grow_with_the_weekends_when_locked(self):
        self._set_credit(0, last_outbrake_race=self.other_race)
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.next_weekend_url)
        for round_number in range(3, 8):
            weekend = Weekend.objects.create(
                circuit=self.regular_weekend.circuit,
                event_name=f"GP {round_number}",
                round_number=round_number,
                season=2026,
                weekend_type="regular",
                race_start=timezone.now() + timedelta(days=7 * round_number),
            )
            Race.objects.create(weekend=weekend, type="regular")
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.next_weekend_url)

        self.assertEqual(len(few.captured_queries), len(many.captured_queries))


class SaturdayQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#186: dopo il via la scelta della qualifica del sabato porta ai risultati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = (
            self.championship.id,
            self.regular_weekend.id,
            self.regular_qualifying.id,
        )
        self.url = reverse("race_qualifying_choice", args=[c, w, q])
        self.results_url = reverse("race_qualifying_results", args=[c, w, q])

    def _start(self):
        self.regular_weekend.qualifying_start = timezone.now() - timedelta(minutes=5)
        self.regular_weekend.save()

    def test_opens_before_the_start(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"driver": driver.id})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerQualifyingChoice.objects.exists())


class SaturdayQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#379: nella scelta della qualifica del sabato, accanto alla griglia, i premi
    di ogni posizione presi dal regolamento, le scelte già usate per scuderia e
    cosa succede se non si sceglie."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_choice",
            args=[
                self.championship.id,
                self.regular_weekend.id,
                self.regular_qualifying.id,
            ],
        )

    def test_rewards_table_follows_the_rulebook(self):
        response = self.client.get(self.url)

        self.assertContains(response, "<details data-open-wide>")
        self.assertContains(response, "Quanto vale ogni posizione")
        for rule in weekend_views.rulebook()["regular_qualifying"]:
            with self.subTest(position=rule["position"]):
                self.assertContains(
                    response, f'<td class="font-semibold">P{rule["position"]}</td>'
                )
        best_discount = -min(
            rule["credit_change"]
            for rule in rules.REGULAR_QUALIFYING_BONUS_BY_POSITION.values()
        )
        self.assertContains(response, f"−{best_discount}</td>")
        self.assertNotContains(response, "pronostica il pilota")

    def test_rewards_table_is_on_the_right_and_scrolls_on_short_screens(self):
        html = self.client.get(self.url).content.decode()

        # Same structure as the Grand Prix choice: grid first, table after it
        self.assertLess(
            html.index('<div class="lg:col-span-2">'),
            html.index('<aside class="card lg:sticky lg:top-20">'),
        )
        self.assertIn("lg:max-h-[calc(100dvh-10rem)] lg:overflow-y-auto", html)
        self.assertIn('<thead class="sticky top-0">', html)

    def test_missed_choice_is_explained(self):
        response = self.client.get(self.url)

        book = weekend_views.rulebook()
        last = book["qualifying_last"]
        self.assertContains(response, f"malus di {last['credit_change']} fantamilioni")
        self.assertContains(response, f"dalla {book['qualifying_burn_from']}ª volta")

    def test_team_picks_count_this_weekend_too(self):
        limit = rules.REGULAR_QUALIFYING_MAX_PICKS_PER_TEAM
        self.assertContains(self.client.get(self.url), f"0 di {limit} usate")

        PlayerQualifyingChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.regular_qualifying,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
        )

        self.assertContains(self.client.get(self.url), f"1 di {limit} usate")


class SprintWeekendQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#187: dopo il via la qualifica a slot dei weekend sprint porta ai risultati;
    #200: pulsanti «Risultati Qualifiche Sprint» e «Risultati Sprint», le due
    sessioni sono già corse."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = (
            self.championship.id,
            self.sprint_weekend.id,
            self.sprint_weekend_qualifying.id,
        )
        self.url = reverse("race_qualifying_multi_choice", args=[c, w, q])
        self.results_url = reverse("race_qualifying_results", args=[c, w, q])
        self.sprint_results_url = reverse(
            "sprint_race_results", args=[c, w, self.sprint_race.id]
        )
        self.sprint_qualifying_results_url = reverse(
            "sprint_race_qualifying_results", args=[c, w, self.sprint_qualifying.id]
        )

    def _start(self):
        self.sprint_weekend.qualifying_start = timezone.now() - timedelta(minutes=5)
        self.sprint_weekend.save()

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"drivers_q1_pass": [driver.id]})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())

    def test_links_to_the_sprint_results(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.sprint_results_url}"')

    def test_sprint_results_button_is_greyed_out_without_results(self):
        self.sprint_race.entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_results_url}"')
        self.assertContains(response, 'aria-disabled="true"')

    def test_links_to_the_sprint_qualifying_results(self):
        response = self.client.get(f"{self.url}?from=play")

        self.assertContains(
            response, f'href="{self.sprint_qualifying_results_url}?from=play"'
        )
        # Le Qualifiche Sprint (venerdì) vengono prima della Sprint (sabato).
        html = response.content.decode()
        self.assertLess(
            html.index("Risultati Qualifiche Sprint"),
            html.index("Risultati Sprint ↗"),
        )

    def test_sprint_qualifying_results_button_is_greyed_out_without_results(self):
        self.sprint_qualifying.qualifying_entries.all().delete()

        response = self.client.get(self.url)

        self.assertNotContains(response, f'href="{self.sprint_qualifying_results_url}')
        self.assertContains(response, 'aria-disabled="true"', count=1)
        # La Sprint ha i risultati: il suo pulsante resta attivo.
        self.assertContains(response, f'href="{self.sprint_results_url}"')


class SprintWeekendQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#380: nella qualifica a slot ogni gruppo dice il suo premio (dal
    regolamento) e quanti piloti sono scelti; le tendine sono obbligatorie e i
    risultati delle sessioni già corse si aprono in una nuova scheda."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_multi_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_weekend_qualifying.id,
            ],
        )

    def test_each_group_shows_its_reward_from_the_rulebook(self):
        response = self.client.get(self.url)

        self.assertContains(response, "I livelli sono a scaletta")
        for rule in weekend_views.rulebook()["multichoice"]:
            with self.subTest(level=rule["label"]):
                self.assertContains(
                    response,
                    f"{rule['label']}: sconto di {rule['credit_discount']} FM sul GP"
                    f" · {rule['qualifying_points']} punti qualifica",
                )

    def test_every_select_is_required(self):
        response = self.client.get(self.url)

        total = sum(rules.MULTI_CHOICE_SLOT_SIZES.values())
        self.assertContains(response, "data-dedupe required", count=total)
        self.assertContains(response, "fantaApp/js/slot-count.js")

    def test_counters_start_from_the_saved_choices(self):
        PlayerQualifyingMultiChoice.objects.create(
            player=ChampionshipPlayer.objects.get(user=self.user),
            qualifying=self.sprint_weekend_qualifying,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            selection_slot="q1_pass",
        )

        response = self.client.get(self.url)

        size = rules.MULTI_CHOICE_SLOT_SIZES["q1_pass"]
        self.assertContains(
            response, f'<span data-slot-count="drivers_q1_pass">1</span>/{size}'
        )
        self.assertContains(
            response, '<span data-slot-count="drivers_q3_top3">0</span>'
        )

    def test_results_open_in_a_new_tab(self):
        response = self.client.get(self.url)

        sq_url = reverse(
            "sprint_race_qualifying_results",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_qualifying.id,
            ],
        )
        self.assertContains(
            response, f'<a href="{sq_url}" target="_blank" rel="noopener"'
        )
        self.assertContains(response, "Risultati Qualifiche Sprint ↗")


class SprintWeekendQualifyingExactPicksTests(WeekendPagesFixture, TestCase):
    """#59: la qualifica a slot vuole esattamente 6/5/3 piloti, da rules.py, e
    la pagina dice lo stesso; i messaggi usano i nomi degli slot."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "race_qualifying_multi_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_weekend_qualifying.id,
            ],
        )

    def test_rules_text_asks_for_exact_counts_from_the_rules(self):
        sizes = rules.MULTI_CHOICE_SLOT_SIZES

        response = self.client.get(self.url)

        self.assertContains(
            response,
            f"esattamente {sizes['q1_pass']} piloti che passeranno il Q1, "
            f"{sizes['q2_pass']} che passeranno il Q2 e la top {sizes['q3_top3']}",
        )
        self.assertNotContains(response, "fino a")

    def _incomplete_post(self):
        """Come il browser: tutte le tendine, due piloti nel Q1 e il resto vuoto."""
        sizes = rules.MULTI_CHOICE_SLOT_SIZES
        self.first, self.second = Driver.objects.filter(
            api_id__in=["drv-smoke-1", "drv-smoke-2"]
        ).order_by("api_id")
        return self.client.post(
            self.url,
            {
                "drivers_q1_pass": [self.first.id, self.second.id]
                + [""] * (sizes["q1_pass"] - 2),
                "drivers_q2_pass": [""] * sizes["q2_pass"],
                "drivers_q3_top3": [""] * sizes["q3_top3"],
            },
        )

    def test_too_few_drivers_lists_every_round(self):
        # #390: un messaggio solo con i mancanti di tutti i turni.
        sizes = rules.MULTI_CHOICE_SLOT_SIZES

        response = self._incomplete_post()

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f"Piloti mancanti: {sizes['q1_pass'] - 2} nel Q1, "
            f"{sizes['q2_pass']} nel Q2, {sizes['q3_top3']} nel Q3.",
        )
        self.assertContains(response, f"Mancano {sizes['q1_pass'] - 2} piloti</p>")
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())

    def test_too_few_drivers_keeps_the_submitted_choices(self):
        # #390: niente redirect, le scelte inviate restano nelle tendine e le
        # tendine vuote sono segnate.
        response = self._incomplete_post()

        self.assertContains(response, f'value="{self.first.id}" selected', count=1)
        self.assertContains(response, f'value="{self.second.id}" selected', count=1)
        self.assertContains(
            response, '<span data-slot-count="drivers_q1_pass">2</span>'
        )
        total = sum(rules.MULTI_CHOICE_SLOT_SIZES.values())
        self.assertContains(response, 'aria-invalid="true"', count=total - 2)

    def test_complete_page_has_nothing_marked(self):
        response = self.client.get(self.url)

        self.assertNotContains(response, 'aria-invalid="true"')
        self.assertContains(
            response, 'id="missing_q1_pass" class="slot-missing"', count=1
        )
        self.assertContains(response, 'aria-describedby="missing_q3_top3"')
        self.assertContains(
            response, '<p class="slot-summary" data-slot-summary role="alert" hidden>'
        )

    def test_too_many_drivers_names_the_slot(self):
        response = self.client.post(
            self.url,
            {"drivers_q1_pass": [str(n) for n in range(1, 8)]},
            follow=True,
        )

        self.assertContains(
            response, "Hai superato il limite per «Passano il Q1»: massimo 6 piloti."
        )
        self.assertNotContains(response, "q1_pass:")
        self.assertFalse(PlayerQualifyingMultiChoice.objects.exists())


class SprintQualifyingRewardsTests(WeekendPagesFixture, TestCase):
    """#381: nella scelta delle Qualifiche Sprint ogni turno dice le posizioni
    che servono e il premio, dal regolamento; le regole spiegano cascata, sconto
    del pronostico inserito e bonus legato alla scelta della Sprint."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.url = reverse(
            "sprint_race_qualifying_choice",
            args=[
                self.championship.id,
                self.sprint_weekend.id,
                self.sprint_qualifying.id,
            ],
        )

    def test_each_turn_shows_positions_and_reward(self):
        cuts = rules.SPRINT_SHOOTOUT_CUTS

        response = self.client.get(self.url)

        self.assertContains(response, f"Fuori dai primi {cuts['sq1']}")
        self.assertContains(response, f"P{cuts['sq1'] + 1} o oltre")
        self.assertContains(response, f"P{cuts['sq2'] + 1}–P{cuts['sq1']}")
        self.assertContains(response, f"P{cuts['sq3'] + 1}–P{cuts['sq2']}")
        for code in ("sq1", "sq2", "sq3"):
            rule = rules.SPRINT_BONUS_RULES[f"{code}_hit"]
            with self.subTest(turn=code):
                self.assertContains(
                    response, f"sconto di {rule['credit_discount']} FM sulla Sprint"
                )
        modifier = rules.SPRINT_BONUS_RULES["sq3_hit"]["points_modifier"]
        self.assertContains(response, f"+{modifier} punti sulla Sprint")
        self.assertNotContains(response, "SQ1 – eliminato")

    def test_rules_explain_cascade_and_sprint_choice(self):
        response = self.client.get(self.url)

        made = rules.SPRINT_BONUS_RULES["made"]["credit_discount"]
        self.assertContains(response, "I turni sono a cascata")
        self.assertContains(response, f"SQ1 sbagliato lo sconto è di {made} FM")
        self.assertContains(response, "Il bonus vale solo se scegli anche il")


class SprintQualifyingChoiceAccessTests(WeekendPagesFixture, TestCase):
    """#188: dopo il via la scelta delle Qualifiche Sprint porta ai risultati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        c, w, q = self.championship.id, self.sprint_weekend.id, self.sprint_qualifying.id
        self.url = reverse("sprint_race_qualifying_choice", args=[c, w, q])
        self.results_url = reverse("sprint_race_qualifying_results", args=[c, w, q])

    def _start(self):
        self.sprint_weekend.sprint_qualifying_start = timezone.now() - timedelta(
            minutes=5
        )
        self.sprint_weekend.save()

    def test_before_the_start_the_choice_opens(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="driver_sq1"')

    def test_after_the_start_goes_to_the_results(self):
        self._start()

        response = self.client.get(f"{self.url}?from=play")

        self.assertRedirects(
            response, f"{self.results_url}?from=play", fetch_redirect_response=False
        )

    def test_a_post_after_the_start_saves_nothing(self):
        self._start()
        driver = Driver.objects.get(api_id="drv-smoke-1")

        response = self.client.post(self.url, {"driver_sq1": driver.id})

        self.assertRedirects(response, self.results_url, fetch_redirect_response=False)
        self.assertFalse(PlayerSprintQualifyingChoice.objects.exists())

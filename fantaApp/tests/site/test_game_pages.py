from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from fantaApp.services import rules
from fantaApp.tests.base import WeekendPagesFixture


class GameLandingTests(TestCase):
    """/game/ presenta il gioco a tutti; i pulsanti dipendono dal login (#90)."""

    def test_anonymous_visitor_sees_sign_up_and_login_cards(self):
        response = self.client.get(reverse("game"))

        self.assertContains(response, "Inizia a giocare")
        self.assertContains(response, "Bentornato in griglia")
        self.assertNotContains(response, "Bentornato, ")

    def test_logged_in_user_sees_link_to_championships_instead_of_cards(self):
        user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )
        self.client.force_login(user)

        response = self.client.get(reverse("game"))

        self.assertContains(response, "Bentornato, pilota")
        self.assertContains(response, f'href="{reverse("user_dashboard")}"')
        self.assertNotContains(response, "Inizia a giocare")
        self.assertNotContains(response, "Bentornato in griglia")


class GameRulesPageTests(WeekendPagesFixture, TestCase):
    """#81, #230: il regolamento è una pagina pubblica del gioco, letta da
    rules.py; la scheda Info del campionato porta lì."""

    def test_open_to_everyone_with_the_tables(self):
        response = self.client.get(reverse("game_rules"))

        self.assertContains(response, "Regolamento")
        self.assertContains(response, 'id="qualifiche-classico"')
        self.assertContains(response, 'href="#costi"')
        self.assertContains(
            response, f"Ogni giocatore ha {rules.STARTING_CREDIT} fantamilioni"
        )

    def test_numbers_come_from_the_rules(self):
        from fantaApp.services import rules

        with patch.object(rules, "PUPILLO_DISCOUNT_STEP", 7), patch.object(
            rules, "CANCELLED_GP_CREDIT", 60
        ), patch.dict(rules.MULTI_CHOICE_SLOT_SIZES, {"q1_pass": 9}):
            response = self.client.get(reverse("game_rules"))

        self.assertContains(response, "sconta 7 fantamilioni")
        self.assertContains(response, "si tolgono 60")
        self.assertContains(response, "Si pronosticano 9 piloti che passano il Q1")

    def test_championship_info_links_to_the_rules(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_info", args=[self.championship.id])
        )

        self.assertContains(response, f'href="{reverse("game_rules")}"')
        self.assertNotContains(response, "Costo dei piloti")
        self.assertNotIn("rulebook", response.context)

    def test_grand_prix_points_keep_the_decimals(self):
        """#375: i punti del Gran Premio tengono i decimali (#273)."""
        response = self.client.get(reverse("game_rules"))

        self.assertContains(
            response,
            "I punti tengono i decimali: 33 × 1,2 = 39,6, senza arrotondamenti.",
        )
        self.assertNotContains(response, "per eccesso")


class GameFaqPageTests(TestCase):
    """#229: domande frequenti pubbliche, con i numeri del regolamento e i link
    alle sue sezioni."""

    def test_open_to_everyone_with_links_to_the_rules(self):
        response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "Domande frequenti")
        for anchor in ("weekend", "costi", "pupillo", "qualifiche-sprint"):
            self.assertContains(response, f'href="{reverse("game_rules")}#{anchor}"')
        self.assertContains(response, 'id="penalita"')
        # Qualifica del sabato: grazia e pilota bruciato (#153), diversa dal GP (#154).
        self.assertContains(response, "«bruciato»")

    def test_numbers_come_from_the_rules(self):
        from fantaApp.services import rules

        with patch.object(rules, "PUPILLO_DISCOUNT_STEP", 7), patch.dict(
            rules.COST_BY_STANDINGS_POSITION, {1: 99}
        ):
            response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "scende di 7 FM")
        self.assertContains(response, "99 FM per il primo")

    def test_tips_follow_the_rules(self):
        """#260: il gruppo Consigli prende i numeri dalle tabelle del regolamento."""
        from fantaApp.services import rules

        response = self.client.get(reverse("game_faq"))
        self.assertContains(response, 'href="#consigli"')
        self.assertContains(response, 'id="consigli"')
        self.assertContains(response, "circa 83 FM a")
        self.assertContains(response, "Il top da 170 FM")
        self.assertContains(response, "dalla posizione 7 in su")

        with patch.dict(rules.REGULAR_RACE_COST_BY_GRID_POSITION, {1: 150}), patch.dict(
            rules.SPRINT_RACE_COST_BY_GRID_POSITION, {1: 70}
        ):
            response = self.client.get(reverse("game_faq"))

        self.assertContains(response, "Il top da 180 FM")
        self.assertContains(response, "la pole costa 70 FM")


class SprintQualifyingWordingTests(TestCase):
    """#319: regolamento e domande frequenti usano il nome del glossario,
    «Qualifiche Sprint», e non «shootout»."""

    def test_no_shootout_in_rules_and_faq(self):
        for name in ("game_rules", "game_faq"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, "Qualifiche Sprint")
                self.assertNotIn("shootout", response.content.decode().lower())


class GamePageRulesLinksTests(TestCase):
    """#231: la pagina del gioco porta al regolamento e alle domande frequenti,
    da anonimi e da utenti con l'accesso."""

    def test_links_for_everyone(self):
        user = get_user_model().objects.create_user(
            username="lettore", email="lettore@example.com", password="pw123456!"
        )
        for login in (False, True):
            if login:
                self.client.force_login(user)
            with self.subTest(login=login):
                response = self.client.get(reverse("game"))

                self.assertContains(response, f'href="{reverse("game_rules")}"')
                self.assertContains(response, f'href="{reverse("game_faq")}"')


class RulesPenaltiesAndTiebreakersTests(TestCase):
    """#259: il regolamento pubblico descrive penalità e spareggi come da
    regolamento 2026, con sucate solo sul GP e i tagli dello shootout del 2026."""

    def test_sections_and_corrected_texts(self):
        response = self.client.get(reverse("game_rules"))

        for anchor in ("spareggi", "penalita"):
            self.assertContains(response, f'id="{anchor}"')
            self.assertContains(response, f'href="#{anchor}"')
        # Due processi diversi: GP (C.3, #154) e qualifica del sabato (D.1.a.2, #153).
        self.assertContains(response, "Gran Premio non scelto")
        self.assertContains(response, "«bruciato»")
        self.assertContains(response, "Le Sprint non contano")
        self.assertNotContains(response, "sprint incluse")
        self.assertContains(response, "fuori dai primi 16")
        self.assertNotContains(response, "oltre la 15")
        self.assertContains(response, "la parte che avanza si toglie dal costo")


class FooterRulesLinksTests(TestCase):
    """#232: il footer, presente in tutte le pagine, porta a regolamento e
    domande frequenti."""

    def test_footer_links_on_every_page(self):
        for name in ("home", "game", "login", "f1_drivers_standings"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("game_rules")}"')
                self.assertContains(response, f'href="{reverse("game_faq")}"')

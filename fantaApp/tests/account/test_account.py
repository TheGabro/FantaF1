from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from fantaApp.models import Championship, ChampionshipPlayer, League


class AccountOverviewTests(TestCase):
    """#96: area account, panoramica raggiungibile dal menu utente."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )

    def test_requires_login(self):
        url = reverse("account")

        self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}")

    def test_shows_the_account_data_and_the_championships_link(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("account"))

        self.assertContains(response, "pilota@example.com")
        self.assertContains(response, "Non giochi ancora in nessun campionato.")
        self.assertContains(response, f'href="{reverse("user_dashboard")}"')
        # La voce Account del menu utente e quella del menu laterale sono evidenziate.
        self.assertContains(
            response,
            f'<a href="{reverse("account")}" class="nav-link" aria-current="page">',
        )


class AccountPersonalDataTests(TestCase):
    """#97: Account → Dati personali, username, nome e cognome."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )
        get_user_model().objects.create_user(
            username="occupato",
            email="occupato@example.com",
            password="Pista-Monza-1922",
        )
        self.client.force_login(self.user)

    def _save(self, **data):
        return self.client.post(
            reverse("account_profile"),
            {"username": "pilota", "first_name": "", "last_name": "", **data},
            follow=True,
        )

    def test_saves_the_data_with_a_confirmation(self):
        response = self._save(
            username="pilota-nuovo", first_name="Ada", last_name="Rossi"
        )

        self.user.refresh_from_db()
        self.assertEqual(
            (self.user.username, self.user.first_name, self.user.last_name),
            ("pilota-nuovo", "Ada", "Rossi"),
        )
        self.assertContains(response, "Dati personali salvati.")

    def test_username_already_taken_is_rejected_in_italian(self):
        response = self._save(username="occupato")

        self.assertContains(response, "Questo username è già in uso.")
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "pilota")

    def test_player_names_in_championships_do_not_change(self):
        championship = Championship.objects.create(name="Coppa", year=2026)
        league = League.objects.create(championship=championship, name="Lega")
        player = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=championship,
            league=league,
            player_name="Pilota",
        )

        self._save(username="pilota-nuovo")

        player.refresh_from_db()
        self.assertEqual(player.player_name, "Pilota")

    def test_email_is_shown_but_not_editable(self):
        response = self.client.get(reverse("account_profile"))

        self.assertContains(response, "pilota@example.com")
        self.assertNotContains(response, 'name="email"')


class AccountChangePasswordTests(TestCase):
    """#98: Account → Sicurezza, cambio password restando collegati."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="Pista-Monza-1922"
        )
        self.client.force_login(self.user)

    def _change(self, old, new1, new2=None):
        return self.client.post(
            reverse("account_security"),
            {"old_password": old, "new_password1": new1, "new_password2": new2 or new1},
            follow=True,
        )

    def test_success_keeps_the_user_logged_in(self):
        response = self._change("Pista-Monza-1922", "Curva-Parabolica-71")

        self.assertContains(response, "Password cambiata.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Curva-Parabolica-71"))
        # Ancora dentro: la pagina dell'account si apre senza passare dal login.
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)

    def test_wrong_current_password_is_an_error(self):
        response = self._change("sbagliata", "Curva-Parabolica-71")

        self.assertContains(response, "La password attuale non è corretta.")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("Pista-Monza-1922"))

    def test_rules_and_errors_are_in_italian(self):
        page = self.client.get(reverse("account_security"))
        self.assertContains(page, "La tua password deve contenere almeno 8 caratteri.")

        response = self._change("Pista-Monza-1922", "password123")
        self.assertContains(response, "Questa password è troppo comune.")

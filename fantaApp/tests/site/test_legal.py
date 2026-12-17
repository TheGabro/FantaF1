from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse


class PrivacyPageTests(TestCase):
    """#107: informativa privacy aperta a tutti, raggiungibile dal footer e
    richiamata sotto il pulsante di registrazione."""

    def test_open_to_everyone(self):
        from fantaApp.views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("privacy"))

        self.assertContains(response, "Informativa sulla privacy")
        self.assertContains(response, "contitolari del trattamento")
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertContains(response, "17 dicembre 2026")
        for anchor in ("titolari", "dati", "conservazione", "cookie", "diritti"):
            self.assertContains(response, f'id="{anchor}"')

    def test_profile_link_only_with_login(self):
        response = self.client.get(reverse("privacy"))
        self.assertNotContains(response, f'href="{reverse("account_profile")}"')

        user = get_user_model().objects.create_user(
            username="lettore", email="lettore@example.com", password="pw123456!"
        )
        self.client.force_login(user)
        response = self.client.get(reverse("privacy"))
        self.assertContains(response, f'href="{reverse("account_profile")}"')

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "game_rules"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("privacy")}"')

    def test_sign_up_notice(self):
        response = self.client.get(reverse("register"))

        self.assertContains(response, "almeno 18 anni")
        self.assertContains(response, f'href="{reverse("privacy")}"')


class TermsPageTests(TestCase):
    """#109: termini d'uso aperti a tutti, raggiungibili dal footer e accettati
    con la registrazione."""

    def test_open_to_everyone(self):
        from fantaApp.views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("terms"))

        self.assertContains(response, "Termini e condizioni d'uso")
        self.assertContains(response, "gratuito e senza scopo di lucro")
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertContains(response, f'href="{reverse("game_rules")}"')
        self.assertContains(response, f'href="{reverse("privacy")}"')
        self.assertContains(response, "17 novembre 2026")

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "privacy"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("terms")}"')

    def test_accepted_at_sign_up(self):
        response = self.client.get(reverse("register"))

        self.assertContains(response, "accetti i")
        self.assertContains(response, f'href="{reverse("terms")}"')


class AboutPageTests(TestCase):
    """#108: Chi siamo aperta a tutti, con i soprannomi del team e i contatti
    senza telefoni."""

    def test_open_to_everyone(self):
        from fantaApp.views.site.privacy import CONTACT_EMAIL

        response = self.client.get(reverse("about"))

        self.assertContains(response, "Chi siamo")
        for nickname in ("Fede", "Pile", "Vice", "TheGabro"):
            self.assertContains(response, nickname)
        self.assertContains(response, f'href="mailto:{CONTACT_EMAIL}"')
        self.assertNotContains(response, "missionwinnow")

    def test_footer_link_on_every_page(self):
        for name in ("home", "game", "login", "terms"):
            with self.subTest(route=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, f'href="{reverse("about")}"')

import re

from django import forms
from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import Client, TestCase
from django.urls import reverse

from fantaApp.models import Championship, League


class LoginNextRedirectTests(TestCase):
    """F0: il ritorno dal login, su cui poggia ogni link d'invito."""

    def setUp(self):
        self.client = Client()
        get_user_model().objects.create_user(
            username="next-user",
            email="next@example.com",
            password="password123",
        )

    def test_login_returns_to_requested_internal_page(self):
        target = reverse("user_dashboard")
        response = self.client.post(
            reverse("login"),
            {"identifier": "next-user", "password": "password123", "next": target},
        )

        self.assertRedirects(response, target)

    def test_login_ignores_external_next(self):
        response = self.client.post(
            reverse("login"),
            {
                "identifier": "next-user",
                "password": "password123",
                "next": "https://evil.example.com/",
            },
        )

        self.assertRedirects(response, reverse("user_dashboard"))

    def test_register_logs_in_and_returns_to_next(self):
        # #94: dopo l'iscrizione si entra subito e si torna a next (es. un invito).
        target = reverse("create_championship")
        response = self.client.post(
            reverse("register"),
            {
                "username": "brand-new",
                "email": "brand-new@example.com",
                "password": "Pista-Monza-1922",
                "password2": "Pista-Monza-1922",
                "next": target,
            },
        )

        self.assertRedirects(response, target)
        self.assertEqual(
            int(self.client.session["_auth_user_id"]),
            get_user_model().objects.get(username="brand-new").pk,
        )


class FormFieldErrorsLinkedTests(TestCase):
    """#292: a field with errors has aria-invalid and aria-describedby pointing
    to its error list (after the help text, if any), in every form of the site."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )

    def assertErrorsLinked(self, response, fields):
        html = response.content.decode()
        tags = {
            re.search(r'\bname="([^"]+)"', tag).group(1): tag
            for tag in re.findall(r"<(?:input|select|textarea)\b[^>]*>", html)
            if 'name="' in tag
        }
        for name in fields:
            with self.subTest(field=name):
                tag = tags[name]
                self.assertIn('aria-invalid="true"', tag)
                described_by = re.search(r'aria-describedby="([^"]+)"', tag).group(1)
                self.assertIn(f"id_{name}_error", described_by.split())
                for target in described_by.split():
                    self.assertIn(f'id="{target}"', html)  # no dangling reference
        # Only the fields with errors are marked invalid.
        self.assertEqual(html.count('aria-invalid="true"'), len(fields))

    def test_filters_keep_the_help_text_and_add_the_error(self):
        class SampleForm(forms.Form):
            name = forms.CharField(
                widget=forms.TextInput(attrs={"aria-describedby": "id_name_help"})
            )

        template = Template(
            "{% load form_a11y %}{{ form.name|linked_to_errors }}{{ form.name|errors_with_id }}"
        )
        invalid = template.render(Context({"form": SampleForm(data={})}))
        valid = template.render(Context({"form": SampleForm(data={"name": "Dave"})}))

        self.assertIn('aria-invalid="true"', invalid)
        self.assertIn('aria-describedby="id_name_help id_name_error"', invalid)
        self.assertIn('<ul id="id_name_error" class="errorlist"><li>', invalid)
        self.assertNotIn("aria-invalid", valid)
        self.assertIn('aria-describedby="id_name_help"', valid)
        self.assertNotIn("errorlist", valid)

    def test_login(self):
        response = self.client.post(reverse("login"), {})

        self.assertErrorsLinked(response, ["identifier", "password"])

    def test_login_error_box_is_announced(self):
        response = self.client.post(
            reverse("login"), {"identifier": "pilota", "password": "sbagliata"}
        )

        self.assertContains(response, 'text-accent" role="alert">')

    def test_register(self):
        response = self.client.post(reverse("register"), {})

        self.assertErrorsLinked(
            response, ["username", "email", "password", "password2"]
        )

    def test_account_profile(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("account_profile"), {"username": ""})

        self.assertErrorsLinked(response, ["username"])

    def test_account_security(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("account_security"), {})

        self.assertErrorsLinked(
            response, ["old_password", "new_password1", "new_password2"]
        )

    def test_create_championship(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("create_championship"),
            {
                "name": "",
                "leagues-TOTAL_FORMS": "0",
                "leagues-INITIAL_FORMS": "0",
                "leagues-MIN_NUM_FORMS": "0",
                "leagues-MAX_NUM_FORMS": "1000",
            },
        )

        self.assertErrorsLinked(response, ["name"])

    def test_join_championship(self):
        championship = Championship.objects.create(name="Aperto", year=2026, is_private=False)
        League.objects.create(championship=championship, name="Serie A")
        League.objects.create(championship=championship, name="Serie B")
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("join_championship", args=[championship.id]),
            {"player_name": "", "league": ""},
        )

        self.assertErrorsLinked(response, ["player_name", "league"])


class AuthPagesTests(TestCase):
    """#94: iscrizione e accesso, testi e regole in italiano."""

    def _register(self, **overrides):
        data = {
            "username": "nuovo",
            "email": "nuovo@example.com",
            "password": "Pista-Monza-1922",
            "password2": "Pista-Monza-1922",
            **overrides,
        }
        return self.client.post(reverse("register"), data)

    def test_sign_up_page_shows_the_password_rules_in_italian(self):
        response = self.client.get(reverse("register"))

        self.assertContains(
            response, "La tua password deve contenere almeno 8 caratteri."
        )
        self.assertContains(response, 'aria-describedby="id_password_help"')

    def test_sign_up_logs_in_and_lands_on_my_championships(self):
        response = self._register()

        self.assertRedirects(response, reverse("user_dashboard"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_weak_passwords_are_rejected_in_italian(self):
        response = self._register(password="password123", password2="password123")

        self.assertContains(response, "Questa password è troppo comune.")
        self.assertFalse(get_user_model().objects.filter(username="nuovo").exists())

    def test_email_is_required(self):
        response = self._register(email="")

        self.assertContains(response, "Questo campo è obbligatorio.")
        self.assertFalse(get_user_model().objects.filter(username="nuovo").exists())

    def test_login_error_does_not_reveal_whether_the_user_exists(self):
        get_user_model().objects.create_user(
            username="esiste", email="esiste@example.com", password="Pista-Monza-1922"
        )

        unknown = self.client.post(
            reverse("login"), {"identifier": "nessuno", "password": "x"}
        )
        wrong = self.client.post(
            reverse("login"), {"identifier": "esiste", "password": "sbagliata"}
        )

        for response in (unknown, wrong):
            self.assertContains(response, "Username, email o password non corretti.")

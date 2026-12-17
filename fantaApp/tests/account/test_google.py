from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone


@override_settings(
    GOOGLE_CLIENT_ID="client-id.apps.googleusercontent.com",
    GOOGLE_CLIENT_SECRET="secret",
)
class GoogleSignInTests(TestCase):
    """#363: sign-in and sign-up with Google."""

    CLAIMS = {
        "sub": "google-123",
        "email": "mario.rossi@gmail.com",
        "email_verified": True,
        "given_name": "Mario",
        "family_name": "Rossi",
    }

    def _callback(self, claims=None, next_url=None):
        # google_login stores state/next in the session as in the real flow;
        # the token exchange is replaced by the claims.
        self.client.get(reverse("google_login"), {"next": next_url} if next_url else {})
        with patch(
            "fantaApp.services.google_auth.fetch_claims",
            return_value=claims or self.CLAIMS,
        ):
            return self.client.get(
                reverse("google_callback"), {"code": "c", "state": "s"}
            )

    def _logged_user(self):
        return int(self.client.session["_auth_user_id"])

    def test_login_redirects_to_google_with_state(self):
        response = self.client.get(reverse("google_login"))

        self.assertTrue(response.url.startswith("https://accounts.google.com/"))
        self.assertIn(f"state={self.client.session['google_oauth_state']}", response.url)

    @override_settings(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="")
    def test_disabled_without_client(self):
        self.assertEqual(self.client.get(reverse("google_login")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("login")), "Continua con Google")

    def test_forged_state_is_rejected(self):
        self.client.get(reverse("google_login"))

        response = self.client.get(
            reverse("google_callback"), {"code": "c", "state": "forged"}
        )

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_known_google_account_logs_in(self):
        user = get_user_model().objects.create_user(
            "mario", "altra@example.com", google_sub="google-123"
        )

        response = self._callback()

        self.assertRedirects(response, reverse("user_dashboard"), fetch_redirect_response=False)
        self.assertEqual(self._logged_user(), user.pk)

    def test_same_email_links_the_existing_account(self):
        user = get_user_model().objects.create_user(
            "mario", "Mario.Rossi@gmail.com", "pw123456!"
        )

        self._callback()

        user.refresh_from_db()
        self.assertEqual(user.google_sub, "google-123")
        self.assertEqual(self._logged_user(), user.pk)

    def test_email_of_another_google_account_is_rejected(self):
        get_user_model().objects.create_user(
            "mario", "mario.rossi@gmail.com", google_sub="google-999"
        )

        response = self._callback()

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_new_user_chooses_username_and_signs_up(self):
        get_user_model().objects.create_user("mario.rossi", "x@example.com")

        response = self._callback(next_url=reverse("account"))
        self.assertRedirects(response, reverse("google_signup"), fetch_redirect_response=False)
        # The suggestion skips the taken username.
        self.assertContains(self.client.get(reverse("google_signup")), 'value="mario.rossi2"')

        response = self.client.post(reverse("google_signup"), {"username": "SuperMario"})

        self.assertRedirects(response, reverse("account"), fetch_redirect_response=False)
        user = get_user_model().objects.get(username="SuperMario")
        self.assertEqual(
            (user.email, user.first_name, user.google_sub),
            ("mario.rossi@gmail.com", "Mario", "google-123"),
        )
        self.assertFalse(user.has_usable_password())
        self.assertEqual(self._logged_user(), user.pk)

    def test_signup_without_google_goes_to_login(self):
        response = self.client.get(reverse("google_signup"))

        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_google_user_sets_a_password(self):
        user = get_user_model().objects.create_user("mario", "m@example.com")
        user.set_unusable_password()
        user.save()
        self.client.force_login(user)

        self.assertContains(self.client.get(reverse("account_security")), "Imposta una password")
        self.client.post(
            reverse("account_security"),
            {"new_password1": "Rossa-Monza-1950", "new_password2": "Rossa-Monza-1950"},
        )

        user.refresh_from_db()
        self.assertTrue(user.check_password("Rossa-Monza-1950"))


@override_settings(GOOGLE_CLIENT_ID="client-id")
class GoogleIdTokenTests(TestCase):
    """#363: the id_token is trusted only if signed by Google for this client."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from cryptography.hazmat.primitives.asymmetric import rsa

        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _verify(self, nonce="n", **overrides):
        import jwt
        from fantaApp.services import google_auth

        now = int(timezone.now().timestamp())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": "client-id",
            "sub": "google-123",
            "email": "m@gmail.com",
            "email_verified": True,
            "nonce": "n",
            "iat": now,
            "exp": now + 600,
            **overrides,
        }
        token = jwt.encode(claims, self.private_key, algorithm="RS256")
        signing_key = SimpleNamespace(key=self.private_key.public_key())
        with patch.object(
            google_auth._jwks_client, "get_signing_key_from_jwt", return_value=signing_key
        ):
            return google_auth.verify_id_token(token, nonce)

    def test_valid_token(self):
        self.assertEqual(self._verify()["sub"], "google-123")

    def test_untrusted_tokens_are_rejected(self):
        from fantaApp.services.google_auth import GoogleAuthError

        cases = {
            "other client": {"aud": "someone-else"},
            "other issuer": {"iss": "https://evil.example.com"},
            "expired": {"exp": int(timezone.now().timestamp()) - 10},
            "replayed nonce": {"nonce": "old"},
            "unverified email": {"email_verified": False},
        }
        for name, overrides in cases.items():
            with self.subTest(name), self.assertRaises(GoogleAuthError):
                self._verify(**overrides)

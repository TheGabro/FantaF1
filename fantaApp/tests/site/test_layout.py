import json
import re
from unittest.mock import patch

from django.conf import settings as django_settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.base import Message
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse

from fantaApp.models import Weekend
from fantaApp.tests.base import WeekendPagesFixture


class SiteHeaderTests(TestCase):
    """Header e footer uguali ovunque, menu accessibili (#93). Nell'header solo il
    logo, il tema e accesso/iscrizione o il menu utente, anche su mobile (#131)."""

    def _parts(self, response):
        html = response.content.decode()
        header = html[html.index("<header") : html.index("</header>")]
        footer = html[html.index("<footer") : html.index("</footer>")]
        return header, footer

    def test_anonymous_visitor_gets_the_logo_and_the_login_links_only(self):
        header, footer = self._parts(self.client.get(reverse("game")))

        self.assertEqual(header.count(f'href="{reverse("home")}"'), 1)  # il logo
        self.assertIn(f'href="{reverse("login")}"', header)
        self.assertIn(f'href="{reverse("register")}"', header)
        for name in ("f1_drivers_standings", "game", "user_dashboard"):
            with self.subTest(route=name):
                self.assertNotIn(f'href="{reverse(name)}"', header)
        # Niente pannello mobile: non c'è più niente da metterci.
        self.assertNotIn("nav-toggle", header)
        self.assertNotIn('id="user-menu"', header)
        # Le pagine tolte dall'header restano raggiungibili dal footer.
        for name in ("home", "f1_drivers_standings", "game"):
            with self.subTest(footer=name):
                self.assertIn(f'href="{reverse(name)}"', footer)

    def test_logged_in_user_gets_the_user_menu_only(self):
        user = get_user_model().objects.create_user(
            username="pilota", email="pilota@example.com", password="password123"
        )
        self.client.force_login(user)

        header, _ = self._parts(self.client.get(reverse("user_dashboard")))

        self.assertIn('aria-controls="user-menu" aria-expanded="false"', header)
        self.assertIn(f'href="{reverse("account")}"', header)
        # La voce della sezione aperta è evidenziata anche nel menu utente.
        self.assertIn(
            f'<a href="{reverse("user_dashboard")}" class="nav-link" '
            'aria-current="page">',
            header,
        )
        self.assertIn(f'action="{reverse("logout")}"', header)
        self.assertEqual(header.count(f'href="{reverse("home")}"'), 1)  # il logo
        for name in ("login", "register", "f1_drivers_standings", "game"):
            with self.subTest(route=name):
                self.assertNotIn(f'href="{reverse(name)}"', header)
        self.assertNotIn("nav-toggle", header)

    def test_toasts_are_announced_and_errors_are_alerts(self):
        html = render_to_string(
            "fantaApp/base.html",
            {
                "messages": [
                    Message(messages.SUCCESS, "Scelta salvata"),
                    Message(messages.ERROR, "Credito insufficiente"),
                ]
            },
        )

        self.assertIn('role="status" aria-live="polite"', html)
        self.assertEqual(html.count('role="alert"'), 1)
        # #291: app.js keeps role="alert" toasts until closed, so every toast
        # needs its close button, at least 32×32 px (.toast-close).
        self.assertEqual(
            html.count('data-toast-close class="toast-close" aria-label="Chiudi l\'avviso"'),
            2,
        )


class SelfHostedFontTests(TestCase):
    """#274: il font arriva dal nostro sito, nessuna pagina chiama Google Fonts
    (l'IP di chi visita non va a Google)."""

    def test_pages_do_not_call_google(self):
        response = self.client.get(reverse("game"))

        self.assertNotContains(response, "fonts.googleapis.com")
        self.assertNotContains(response, "fonts.gstatic.com")
        self.assertContains(response, "titillium-web-latin-400-normal.woff2")

    def test_server_error_page_neither(self):
        html = render_to_string("500.html")

        self.assertNotIn("fonts.googleapis.com", html)

    def test_every_font_in_the_css_exists(self):
        css_path = finders.find("fantaApp/css/main.css")
        with open(css_path, encoding="utf-8") as css:
            urls = re.findall(r"url\(\"?\.\./(fonts/[^)\"]+)", css.read())

        self.assertEqual(len(urls), 8)  # 4 pesi × latino e latino esteso
        for url in urls:
            self.assertIsNotNone(finders.find(f"fantaApp/{url}"), url)


class ErrorPagesTests(TestCase):
    """#68: pagine d'errore con lo stile del sito. Nei test DEBUG è False, come
    in produzione, quindi Django usa 404.html e 500.html."""

    def test_unknown_address_shows_the_404_page(self):
        response = self.client.get("/pagina-che-non-esiste/")

        self.assertTemplateUsed(response, "404.html")
        self.assertContains(response, "Pagina non trovata", status_code=404)
        self.assertContains(response, f'href="{reverse("home")}"', status_code=404)
        self.assertNotContains(response, "I miei campionati", status_code=404)

    def test_logged_in_users_can_go_back_to_their_championships(self):
        user = get_user_model().objects.create_user(
            username="perso", email="perso@example.com", password="pw123456!"
        )
        self.client.force_login(user)

        # Anche i 404 delle view (get_object_or_404) usano la stessa pagina.
        response = self.client.get(reverse("championship_dashboard", args=[999]))

        self.assertContains(response, "Pagina non trovata", status_code=404)
        self.assertContains(
            response, f'href="{reverse("user_dashboard")}"', status_code=404
        )

    def test_server_error_shows_the_500_page(self):
        self.client.raise_request_exception = False

        with patch("fantaApp.views.site.home.render", side_effect=RuntimeError):
            response = self.client.get(reverse("home"))

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "Qualcosa è andato storto", status_code=500)
        self.assertContains(response, 'href="/"', status_code=500)


class TeamNameContrastTests(TestCase):
    """#293: in the light theme every team name in the driver picker reads at
    4.5:1 on its tinted panel, also at 18 px on phones. Same formulas as the CSS
    in frontend/input.css: panel = color-mix(team 8%, white), name =
    color-mix(team --team-name-mix, black), both interpolated in sRGB."""

    PANEL_TINT = 0.08
    DEFAULT_NAME_MIX = 0.82

    @staticmethod
    def _luminance(rgb):
        channels = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in (value / 255 for value in rgb)
        ]
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    @staticmethod
    def _mix(color, other, share):
        return [c * share + o * (1 - share) for c, o in zip(color, other)]

    def test_every_team_name_reaches_4_5_to_1_in_the_light_theme(self):
        css = (django_settings.BASE_DIR / "frontend" / "input.css").read_text(
            encoding="utf-8"
        )
        teams = dict(
            re.findall(r"\.(team-[a-z]+)\s*\{\s*--team:\s*#([0-9a-f]{6});", css)
        )
        mixes = {}
        for selectors, percent in re.findall(
            r"([^{}]+)\{\s*--team-name-mix:\s*(\d+)%;", css
        ):
            for selector in re.findall(r"\.(team-[a-z]+)", selectors):
                mixes[selector] = int(percent) / 100
        self.assertGreaterEqual(len(teams), 11)

        for team, hex_color in teams.items():
            with self.subTest(team=team):
                color = [int(hex_color[i : i + 2], 16) for i in (0, 2, 4)]
                panel = self._mix(color, [255, 255, 255], self.PANEL_TINT)
                name = self._mix(
                    color, [0, 0, 0], mixes.get(team, self.DEFAULT_NAME_MIX)
                )
                lighter, darker = sorted(
                    (self._luminance(panel), self._luminance(name)), reverse=True
                )
                self.assertGreaterEqual((lighter + 0.05) / (darker + 0.05), 4.5)


class ShareMetaTests(WeekendPagesFixture, TestCase):
    """Anteprima dei link nelle chat (#295): le pagine pubbliche hanno titolo,
    descrizione e immagine Open Graph, con indirizzi completi."""

    GENERIC_DESCRIPTION = "Sfida i tuoi amici: scegli i piloti a ogni weekend di gara"

    @staticmethod
    def _meta(html, attribute, name):
        match = re.search(rf'<meta {attribute}="{name}" content="([^"]*)"', html)
        return match and match.group(1)

    def _public_urls(self):
        urls = {name: reverse(name) for name in self.PUBLIC_PAGES}
        for name, args in self.PUBLIC_PAGES_WITH_ARGS.items():
            urls[name] = reverse(name, args=args)
        return urls

    def test_public_pages_have_their_own_description_and_open_graph(self):
        for name, url in self._public_urls().items():
            with self.subTest(route=name):
                html = self.client.get(url).content.decode()
                description = self._meta(html, "name", "description")

                self.assertTrue(description)
                self.assertNotIn(self.GENERIC_DESCRIPTION, description)
                self.assertEqual(
                    self._meta(html, "property", "og:description"), description
                )
                self.assertTrue(self._meta(html, "property", "og:title"))
                self.assertEqual(
                    self._meta(html, "property", "og:url"), f"http://testserver{url}"
                )
                self.assertEqual(
                    self._meta(html, "property", "og:image"),
                    "http://testserver/static/fantaApp/img/share-preview.jpg",
                )
                self.assertEqual(
                    self._meta(html, "name", "twitter:card"), "summary_large_image"
                )

    def test_preview_image_exists(self):
        self.assertTrue(finders.find("fantaApp/img/share-preview.jpg"))

    def test_other_pages_fall_back_to_the_generic_description(self):
        self.client.force_login(self.user)

        html = self.client.get(reverse("user_dashboard")).content.decode()

        self.assertIn(self.GENERIC_DESCRIPTION, self._meta(html, "name", "description"))
        self.assertEqual(self._meta(html, "property", "og:locale"), "it_IT")

    def test_race_results_preview_names_the_weekend(self):
        weekend = Weekend.objects.get(season=2026, round_number=1)

        html = self.client.get(
            reverse("f1_race_results", args=[2026, 1])
        ).content.decode()

        self.assertIn(weekend.event_name, self._meta(html, "property", "og:title"))
        self.assertIn(weekend.event_name, self._meta(html, "name", "description"))

    def test_invite_link_opened_without_login_previews_the_invite(self):
        invite_url = reverse("invite_accept", args=["token-di-prova"])

        response = self.client.get(invite_url, follow=True)
        html = response.content.decode()

        self.assertIn("invitato", self._meta(html, "property", "og:title"))

    def test_og_url_leaves_out_the_query_string(self):
        html = self.client.get(
            reverse("login") + "?next=/championships/&from=https://example.com"
        ).content.decode()

        self.assertEqual(
            self._meta(html, "property", "og:url"),
            f"http://testserver{reverse('login')}",
        )

    def test_plain_login_page_keeps_its_own_preview(self):
        html = self.client.get(reverse("login")).content.decode()

        self.assertEqual(self._meta(html, "property", "og:title"), "Accedi — Fanta F1")


class SiteIconsTests(TestCase):
    """Icone del sito (#296): favicon dalla radice, icona per la schermata Home di
    iPhone e Android, colore della barra del browser."""

    @staticmethod
    def _png_size(path):
        with open(finders.find(path), "rb") as png:
            header = png.read(24)
        return int.from_bytes(header[16:20], "big"), int.from_bytes(
            header[20:24], "big"
        )

    def test_favicon_ico_at_the_root_redirects_to_the_static_file(self):
        response = self.client.get("/favicon.ico")

        self.assertRedirects(
            response,
            "/static/fantaApp/img/favicon.ico",
            status_code=302,
            fetch_redirect_response=False,
        )
        self.assertTrue(finders.find("fantaApp/img/favicon.ico"))

    def test_pages_link_the_icons_and_the_manifest(self):
        html = self.client.get(reverse("home")).content.decode()

        self.assertIn(
            '<link rel="apple-touch-icon" href="/static/fantaApp/img/apple-touch-icon.png" />',
            html,
        )
        self.assertIn('href="/static/fantaApp/img/favicon.ico" sizes="32x32"', html)
        self.assertIn(
            '<link rel="manifest" href="/static/fantaApp/site.webmanifest" />', html
        )

    def test_theme_color_follows_light_and_dark_theme(self):
        html = self.client.get(reverse("home")).content.decode()

        self.assertIn(
            '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#f9fafb"',
            html,
        )
        self.assertIn(
            '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#1a1b21"',
            html,
        )

    def test_light_theme_has_no_bright_white_surfaces(self):
        """#362: cards and the top menu on an off-white with a light shadow."""
        html = self.client.get(reverse("home")).content.decode()
        with open(finders.find("fantaApp/css/main.css"), encoding="utf-8") as f:
            css = f.read()

        self.assertIn('<header class="site-header ', html)
        self.assertIn("--bg-surface:#f9fafb", css)
        self.assertNotIn("--bg-surface:#fff", css)
        self.assertIn(".site-header{box-shadow:var(--shadow-surface)}", css)
        self.assertIn("box-shadow:var(--shadow-surface)", css.split(".card,")[1][:200])

    def test_icons_have_the_expected_sizes(self):
        self.assertEqual(
            self._png_size("fantaApp/img/apple-touch-icon.png"), (180, 180)
        )
        self.assertEqual(self._png_size("fantaApp/img/icon-192.png"), (192, 192))
        self.assertEqual(self._png_size("fantaApp/img/icon-512.png"), (512, 512))

    def test_manifest_points_to_existing_icons(self):
        with open(finders.find("fantaApp/site.webmanifest"), encoding="utf-8") as f:
            manifest = json.load(f)

        self.assertEqual(manifest["start_url"], "/")
        for icon in manifest["icons"]:
            with self.subTest(icon=icon["src"]):
                self.assertTrue(finders.find(f"fantaApp/{icon['src']}"))
                width, height = (int(n) for n in icon["sizes"].split("x"))
                self.assertEqual(
                    self._png_size(f"fantaApp/{icon['src']}"), (width, height)
                )


class ProductionHstsTests(TestCase):
    """#294: in produzione le risposte HTTPS chiedono al browser di usare solo
    HTTPS per un giorno, senza sottodomini né preload; in sviluppo niente HSTS."""

    def _settings(self, debug):
        import runpy
        from pathlib import Path

        path = Path(django_settings.BASE_DIR) / "FantaF1" / "settings.py"
        with patch.dict("os.environ", {"DEBUG": debug}):
            return runpy.run_path(str(path))

    def test_production_settings_enable_hsts_for_one_day(self):
        production = self._settings("False")

        self.assertEqual(production["SECURE_HSTS_SECONDS"], 86400)
        self.assertNotIn("SECURE_HSTS_INCLUDE_SUBDOMAINS", production)
        self.assertNotIn("SECURE_HSTS_PRELOAD", production)

    def test_development_settings_have_no_hsts(self):
        self.assertNotIn("SECURE_HSTS_SECONDS", self._settings("True"))

    @override_settings(
        SECURE_HSTS_SECONDS=86400, SECURE_SSL_REDIRECT=False
    )
    def test_https_responses_carry_the_header(self):
        response = self.client.get(reverse("game_rules"), secure=True)

        self.assertEqual(response["Strict-Transport-Security"], "max-age=86400")

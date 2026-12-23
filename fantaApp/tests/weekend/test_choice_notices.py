from django.test import TestCase
from django.urls import reverse

from fantaApp.models import ChampionshipPlayer, Driver, PlayerQualifyingMultiChoice
from fantaApp.services import player_choices as pc
from fantaApp.services.weekend_participants import set_seat
from fantaApp.tests.base import WeekendPagesFixture


class ChoiceNoticeBannerTests(WeekendPagesFixture, TestCase):
    """Banner for the qualifying choice deleted by set_seat, on the weekend page
    and on Prossimo weekend, until the player chooses again."""

    TEXT = "non corre nel weekend di GP Sprint"

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        self.out, self.stays = Driver.objects.filter(season=2026).order_by("number")
        PlayerQualifyingMultiChoice.objects.create(
            player=self.player,
            qualifying=self.sprint_weekend_qualifying,
            selection_slot="q1_pass",
            driver=self.out,
        )
        new = Driver.objects.create(
            first_name="Nuovo",
            last_name="Pilota",
            number=3,
            short_name="NEW",
            team=self.out.team,
            season=2026,
            api_id="drv-new",
        )
        set_seat(
            season=2026, from_round=2, driver=new, team=self.out.team, replaces=self.out
        )
        c, w = self.championship.id, self.sprint_weekend.id
        self.pages = [
            (reverse("weekend_details", args=[c, w]), ""),
            (reverse("championship_next_weekend", args=[c]), "?from=play"),
        ]
        self.choice_url = reverse(
            "race_qualifying_choice", args=[c, w, self.sprint_weekend_qualifying.id]
        )

    def test_banner_links_to_the_choice(self):
        for url, origin in self.pages:
            response = self.client.get(url)
            self.assertContains(response, f"Pilota1 Smoke1 {self.TEXT}")
            self.assertContains(response, f'href="{self.choice_url}{origin}"')

    def test_banner_goes_away_after_the_new_choice(self):
        pc.choose_regular_quali_multi_choices(
            player=self.player,
            qualifying=self.sprint_weekend_qualifying,
            selections_by_slot={"q1_pass": [self.stays]},
        )

        for url, _ in self.pages:
            self.assertNotContains(self.client.get(url), self.TEXT)

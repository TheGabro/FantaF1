from datetime import timedelta

from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone, translation

from fantaApp.models import (
    ChampionshipPlayer,
    Driver,
    PlayerQualifyingResult,
    PlayerRaceChoice,
    PlayerRaceResult,
    PlayerSprintQualifyingChoice,
    Race,
)
from fantaApp.services import rules, standings
from fantaApp.tests.base import WeekendPagesFixture
from fantaApp.views import dashboard


class SucateMagateTests(WeekendPagesFixture, TestCase):
    """#167: sucata = 5 punti o meno, magata = 43 punti o più (regolamento C.2, E.2).
    #258: tutte e due solo sul Gran Premio, mai sulla Sprint."""

    def _result(self, player, race, total_points):
        PlayerRaceResult.objects.create(
            player=player,
            race=race,
            credit_spent=0,
            fia_points=0,
            total_points=total_points,
        )

    def _stats(self):
        players = ChampionshipPlayer.objects.filter(
            championship=self.championship
        ).order_by("player_name")
        rows, _, _ = dashboard._season_standings_rows(self.championship, players)
        return {
            row["player"].player_name: (
                row["values"]["magate"],
                row["values"]["sucate"],
            )
            for row in rows
        }

    def test_thresholds_are_included(self):
        player = ChampionshipPlayer.objects.get(user=self.user)
        other = ChampionshipPlayer.objects.create(
            user=self.outsider,
            championship=self.championship,
            league=self.league,
            player_name="Altro",
        )
        sprint_weekend_race = Race.objects.get(
            weekend=self.sprint_weekend, type="regular"
        )

        self._result(player, self.regular_race, 43)  # magata
        self._result(player, sprint_weekend_race, 5)  # sucata
        self._result(other, self.regular_race, 42.9)
        self._result(other, self.sprint_race, 5)  # Sprint: non conta
        self._result(other, sprint_weekend_race, 5.1)

        self.assertEqual(self._stats(), {"Giocatore": ("1", "1"), "Altro": ("0", "0")})

    def test_a_weekend_with_points_only_from_the_sprint_is_a_sucata(self):
        # Esempio di Davide (10/11): 8 punti dalla Sprint e 2 dal GP → sucata.
        player = ChampionshipPlayer.objects.get(user=self.user)
        sprint_weekend_race = Race.objects.get(
            weekend=self.sprint_weekend, type="regular"
        )
        self._result(player, self.sprint_race, 8)
        self._result(player, sprint_weekend_race, 2)

        self.assertEqual(self._stats(), {"Giocatore": ("0", "1")})


class PointsDecimalsTests(WeekendPagesFixture, TestCase):
    """#270: i punti del GP sono punti F1 × moltiplicatore in virgola mobile
    (26 × 1,3 = 33,800000000000004): le pagine ne mostrano al massimo due
    decimali, arrotondati."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)
        self.regular_weekend.race_start = timezone.now() - timedelta(days=1)
        self.regular_weekend.save()
        me = ChampionshipPlayer.objects.get(user=self.user)
        PlayerRaceChoice.objects.create(
            player=me,
            race=self.regular_race,
            driver=Driver.objects.get(api_id="drv-smoke-1"),
            spent_amount=50,
        )
        PlayerRaceResult.objects.create(
            player=me,
            race=self.regular_race,
            credit_spent=50,
            fia_points=26,
            point_multiplier=1.3,
            total_points=26 * 1.3,
        )
        self.args = [
            self.championship.id,
            self.regular_weekend.id,
            self.regular_race.id,
        ]

    def test_all_choices_of_the_grand_prix(self):
        response = self.client.get(reverse("regular_race_all_choices", args=self.args))

        self.assertContains(response, "33,8</td>")
        self.assertContains(response, "×1,3</td>")
        self.assertNotContains(response, "33,800")

    def test_grand_prix_results(self):
        response = self.client.get(reverse("regular_race_results", args=self.args))

        self.assertContains(response, "33,8</dd>")
        self.assertNotContains(response, "33,800")

    def test_the_filter(self):
        template = Template("{% load numbers %}{{ value|decimals }}")
        cases = [
            (26 * 1.3, "33,8"),
            (12.0, "12"),
            (39.6, "39,6"),
            (1.25, "1,25"),
            (33.7999999999, "33,8"),  # arrotonda, non tronca
            (1500, "1500"),
            (None, ""),
        ]
        with translation.override("it"):
            for value, expected in cases:
                self.assertEqual(
                    template.render(Context({"value": value})), expected, value
                )


class SeasonStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#168, E.2: with the same points, one test per tie-breaker, the two
    players equal on all the previous ones. «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_season_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _gp(self, player, points):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.regular_race,
            credit_spent=0,
            fia_points=0,
            total_points=points,
        )

    def test_points_come_first(self):
        ChampionshipPlayer.objects.filter(id=self.me.id).update(total_score=10)
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=500
        )

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_1_more_qualifying_points(self):
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=100
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_fewer_sucate(self):
        self._gp(self.me, rules.SUCATA_POINTS)  # limit included
        self._gp(self.other, rules.SUCATA_POINTS + 1)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_3_more_magate(self):
        self._gp(self.me, rules.MAGATA_POINTS - 1)
        self._gp(self.other, rules.MAGATA_POINTS)  # limit included

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_4_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_5_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_pages_show_the_order_and_the_qualifying_points(self):
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=100
        )
        self.client.force_login(self.user)

        for name in ("championship_general_standings", "championship_league_standings"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name, args=[self.championship.id]))

                rows = response.context["standings_rows"]
                self.assertEqual(
                    [row["player"].player_name for row in rows], ["bruno", "Giocatore"]
                )
                self.assertEqual(rows[0]["values"]["qualifying_points"], "100")
                self.assertContains(response, "Qualifica ∂")
                self.assertContains(response, "A parità di punti")


class SprintStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#169, D.3: with the same Sprint points, one test per tie-breaker, the
    two players equal on all the previous ones. «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_sprint_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _sprint(self, player, *, fia=0, bonus=0, spent=0):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.sprint_race,
            credit_spent=spent,
            fia_points=fia,
            point_modifier=bonus,
            total_points=fia + bonus,
        )

    def _sprint_qualifying_choice(self, player, *, started):
        self.sprint_weekend.sprint_qualifying_start = timezone.now() + timedelta(
            hours=-1 if started else 1
        )
        self.sprint_weekend.save()
        for slot in ("sq1", "sq2"):  # several rows, one choice
            PlayerSprintQualifyingChoice.objects.create(
                player=player,
                qualifying=self.sprint_qualifying,
                driver=Driver.objects.get(api_id=f"drv-smoke-{slot[-1]}"),
                selection_slot=slot,
            )

    def test_points_come_first(self):
        self._sprint(self.me, fia=1)
        self._sprint_qualifying_choice(self.other, started=True)

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_1_more_sprint_race_choices(self):
        self._sprint(self.other)  # chose, 0 points

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_more_sprint_qualifying_choices(self):
        self._sprint_qualifying_choice(self.other, started=True)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_2_a_future_sprint_qualifying_choice_does_not_count(self):
        self._sprint_qualifying_choice(self.other, started=False)

        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_3_more_sprint_qualifying_bonus(self):
        self._sprint(self.me, fia=3)
        self._sprint(self.other, fia=1, bonus=2)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_4_fewer_credits_spent_in_the_sprints(self):
        self._sprint(self.me, spent=20)
        self._sprint(self.other, spent=10)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_5_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_6_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_page_shows_the_order_and_the_tie_breakers(self):
        self._sprint_qualifying_choice(self.other, started=True)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_sprint_standings", args=[self.championship.id])
        )

        rows = response.context["standings_rows"]
        self.assertEqual(
            [row["player"].player_name for row in rows], ["bruno", "Giocatore"]
        )
        self.assertEqual(rows[0]["values"]["sprint_qualifying_choices"], "1")
        self.assertContains(response, "Qualifiche Sprint")
        self.assertContains(response, "A parità di punti")


class QualifyingStandingsTieBreakersTests(WeekendPagesFixture, TestCase):
    """#169: qualifying standings by ∂, then the general tie-breakers.
    «Giocatore» enrolled first."""

    def setUp(self):
        super().setUp()
        self.me = ChampionshipPlayer.objects.get(user=self.user)
        self.other = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="bruno", email="bruno@example.com", password="pw123456!"
            ),
            championship=self.championship,
            league=self.league,
            player_name="bruno",
        )

    def _ranked(self):
        return [
            player.player_name
            for player, _ in standings.rank_qualifying_players(
                ChampionshipPlayer.objects.filter(championship=self.championship)
            )
        ]

    def _gp(self, player, points):
        PlayerRaceResult.objects.create(
            player=player,
            race=self.regular_race,
            credit_spent=0,
            fia_points=0,
            total_points=points,
        )

    def test_qualifying_points_come_first_not_the_general_points(self):
        ChampionshipPlayer.objects.filter(id=self.me.id).update(total_score=100)
        PlayerQualifyingResult.objects.create(
            player=self.other, qualifying=self.regular_qualifying, qualifying_points=10
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_fewer_sucate(self):
        self._gp(self.me, rules.SUCATA_POINTS)
        self._gp(self.other, rules.SUCATA_POINTS + 1)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_more_magate(self):
        self._gp(self.me, rules.MAGATA_POINTS - 1)
        self._gp(self.other, rules.MAGATA_POINTS)

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_more_credits_left(self):
        ChampionshipPlayer.objects.filter(id=self.other.id).update(
            available_credit=self.me.available_credit + 1
        )

        self.assertEqual(self._ranked(), ["bruno", "Giocatore"])

    def test_enrollment_order(self):
        self.assertEqual(self._ranked(), ["Giocatore", "bruno"])

    def test_page_follows_the_order(self):
        self._gp(self.me, rules.SUCATA_POINTS)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("championship_qualifying_standings", args=[self.championship.id])
        )

        self.assertEqual(
            [row["player"].player_name for row in response.context["standings_rows"]],
            ["bruno", "Giocatore"],
        )
        self.assertContains(response, "A parità di punti")

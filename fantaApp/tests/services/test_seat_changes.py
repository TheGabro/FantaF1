from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipPlayer,
    Driver,
    League,
    PlayerChoiceNotice,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerSprintQualifyingChoice,
    Qualifying,
    QualifyingResult,
    Weekend,
)
from fantaApp.services import player_choices as pc
from fantaApp.services.weekend_participants import set_seat
from fantaApp.tests.base import WeekendPagesFixture


class SetSeatQualifyingChoicesTests(WeekendPagesFixture, TestCase):
    """set_seat deletes the qualifying choices on the replaced driver, only for
    qualifyings without results, and leaves the player a notice."""

    def setUp(self):
        super().setUp()
        self.player = ChampionshipPlayer.objects.get(user=self.user)
        other_user = get_user_model().objects.create_user(
            username="altro", email="altro@example.com", password="password123"
        )
        self.other = ChampionshipPlayer.objects.create(
            user=other_user,
            championship=self.championship,
            league=self.league,
            player_name="Altro",
        )
        self.out, self.stays = Driver.objects.filter(season=2026).order_by("number")
        self.team = self.out.team
        self.new = Driver.objects.create(
            first_name="Nuovo",
            last_name="Pilota",
            number=3,
            short_name="NEW",
            team=self.team,
            season=2026,
            api_id="drv-new",
        )
        # The fixture's sprint qualifying has results: open it again
        QualifyingResult.objects.filter(qualifying=self.sprint_qualifying).delete()
        self.open_qualifying = self._qualifying(
            3, qualifying_start=self.regular_weekend.qualifying_start + timedelta(days=21)
        )

        PlayerQualifyingChoice.objects.create(
            player=self.player, qualifying=self.open_qualifying, driver=self.out
        )
        PlayerQualifyingChoice.objects.create(
            player=self.other, qualifying=self.open_qualifying, driver=self.stays
        )
        for slot, driver in (("q1_pass", self.out), ("q2_pass", self.stays)):
            PlayerQualifyingMultiChoice.objects.create(
                player=self.player,
                qualifying=self.sprint_weekend_qualifying,
                selection_slot=slot,
                driver=driver,
            )
        for slot, driver in (("sq1", self.out), ("sq2", self.stays)):
            PlayerSprintQualifyingChoice.objects.create(
                player=self.player,
                qualifying=self.sprint_qualifying,
                selection_slot=slot,
                driver=driver,
            )
        # Already scored: must never change
        self.scored = PlayerQualifyingChoice.objects.create(
            player=self.player, qualifying=self.regular_qualifying, driver=self.out
        )

    def _qualifying(self, round_number, **weekend_fields):
        weekend = Weekend.objects.create(
            circuit=self.regular_weekend.circuit,
            event_name=f"GP {round_number}",
            round_number=round_number,
            season=2026,
            **weekend_fields,
        )
        return Qualifying.objects.create(weekend=weekend, type="regular")

    def _set_seat(self, replaces="out"):
        return set_seat(
            season=2026,
            from_round=1,
            driver=self.new,
            team=self.team,
            replaces=self.out if replaces == "out" else None,
        )

    def _notices(self):
        return set(
            PlayerChoiceNotice.objects.values_list(
                "player_id", "qualifying_id", "removed_driver_id"
            )
        )

    def test_deletes_choices_on_replaced_driver_and_leaves_notices(self):
        changes = self._set_seat()

        for model in (
            PlayerQualifyingChoice,
            PlayerQualifyingMultiChoice,
            PlayerSprintQualifyingChoice,
        ):
            self.assertFalse(
                model.objects.filter(driver=self.out)
                .exclude(qualifying=self.regular_qualifying)
                .exists()
            )
        # Other drivers and the player's other slots stay
        self.assertTrue(
            PlayerQualifyingChoice.objects.filter(
                player=self.other, driver=self.stays
            ).exists()
        )
        self.assertTrue(
            PlayerQualifyingMultiChoice.objects.filter(
                player=self.player, driver=self.stays
            ).exists()
        )
        self.assertTrue(
            PlayerSprintQualifyingChoice.objects.filter(
                player=self.player, driver=self.stays
            ).exists()
        )
        p, o = self.player.id, self.out.id
        self.assertEqual(
            self._notices(),
            {
                (p, self.open_qualifying.id, o),
                (p, self.sprint_weekend_qualifying.id, o),
                (p, self.sprint_qualifying.id, o),
            },
        )
        self.assertIn("R3 regular qualifying: 1 choices on SM1 deleted", changes)
        self.assertIn("R2 sprint qualifying: 1 choices on SM1 deleted", changes)

    def test_qualifying_with_results_is_untouched(self):
        self._set_seat()

        self.assertTrue(PlayerQualifyingChoice.objects.filter(pk=self.scored.pk).exists())
        self.assertFalse(
            PlayerChoiceNotice.objects.filter(qualifying=self.regular_qualifying).exists()
        )

    def test_without_replaces_nothing_is_deleted(self):
        self._set_seat(replaces=None)

        self.assertEqual(PlayerQualifyingChoice.objects.count(), 3)
        self.assertEqual(PlayerQualifyingMultiChoice.objects.count(), 2)
        self.assertEqual(PlayerSprintQualifyingChoice.objects.count(), 2)
        self.assertFalse(PlayerChoiceNotice.objects.exists())

    def test_second_run_adds_nothing(self):
        self._set_seat()
        notices = self._notices()

        changes = self._set_seat()

        self.assertEqual(self._notices(), notices)
        self.assertFalse([c for c in changes if "choices on" in c])

    def test_new_choice_clears_the_notice(self):
        self._set_seat()

        pc.choose_regular_quali_driver(
            player=self.player, qualifying=self.open_qualifying, driver=self.new
        )
        pc.choose_regular_quali_multi_choices(
            player=self.player,
            qualifying=self.sprint_weekend_qualifying,
            selections_by_slot={"q1_pass": [self.new], "q2_pass": [self.stays]},
        )
        pc.choose_sprint_quali_driver(
            player=self.player,
            qualifying=self.sprint_qualifying,
            driver=self.new,
            slot="sq1",
        )
        # Sprint: saved slot by slot, the notice stays until all three are filled
        self.assertEqual(
            list(PlayerChoiceNotice.objects.values_list("qualifying_id", flat=True)),
            [self.sprint_qualifying.id],
        )

        pc.choose_sprint_quali_driver(
            player=self.player,
            qualifying=self.sprint_qualifying,
            driver=self.out,
            slot="sq3",
        )

        self.assertFalse(PlayerChoiceNotice.objects.exists())

    def test_pending_notices_hide_qualifyings_with_results(self):
        self._set_seat()
        QualifyingResult.objects.create(
            qualifying=self.open_qualifying, driver=self.stays, position=1
        )

        notices = pc.pending_choice_notices(self.player)

        self.assertEqual(
            [n.qualifying_id for n in notices],
            [self.sprint_qualifying.id, self.sprint_weekend_qualifying.id],
        )
        self.assertEqual(pc.pending_choice_notices(None), [])

    def test_started_or_cancelled_qualifying_is_untouched(self):
        past = timezone.now() - timedelta(hours=1)
        started = self._qualifying(4, qualifying_start=past)
        cancelled = self._qualifying(
            5,
            qualifying_start=timezone.now() + timedelta(days=30),
            deleted_at=past,
        )
        for qualifying in (started, cancelled):
            PlayerQualifyingChoice.objects.create(
                player=self.player, qualifying=qualifying, driver=self.out
            )

        self._set_seat()

        for qualifying in (started, cancelled):
            self.assertTrue(
                PlayerQualifyingChoice.objects.filter(qualifying=qualifying).exists()
            )
            self.assertFalse(
                PlayerChoiceNotice.objects.filter(qualifying=qualifying).exists()
            )

    def test_pending_notices_hide_started_and_cancelled_qualifyings(self):
        past = timezone.now() - timedelta(hours=1)
        started = self._qualifying(4, qualifying_start=past)
        cancelled = self._qualifying(5, deleted_at=past)
        for qualifying in (started, cancelled):
            PlayerChoiceNotice.objects.create(
                player=self.player, qualifying=qualifying, removed_driver=self.out
            )

        notices = pc.pending_choice_notices(self.player)

        self.assertNotIn(started.id, [n.qualifying_id for n in notices])
        self.assertNotIn(cancelled.id, [n.qualifying_id for n in notices])

    def test_one_notice_per_championship_player(self):
        championship = Championship.objects.create(name="Second Cup", year=2026)
        second = ChampionshipPlayer.objects.create(
            user=self.user,
            championship=championship,
            league=League.objects.create(championship=championship, name="Lega 2"),
            player_name="Giocatore",
        )
        PlayerQualifyingChoice.objects.create(
            player=second, qualifying=self.open_qualifying, driver=self.out
        )

        self._set_seat()

        self.assertEqual(
            set(
                PlayerChoiceNotice.objects.filter(
                    qualifying=self.open_qualifying
                ).values_list("player_id", flat=True)
            ),
            {self.player.id, second.id},
        )

import json
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipPlayer,
    Circuit,
    EventProcessingStatus,
    League,
    Qualifying,
    Race,
    Status,
    Weekend,
)
from fantaApp.services import event_processing as ep, rules


class SyncCancelledWeekendsTests(TestCase):
    """#161: OpenF1 is_cancelled marks the weekend whose race falls inside the meeting."""

    COMMAND = "fantaApp.management.commands.sync_cancelled_weekends"
    UTC = dt_timezone.utc

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Sakhir", country="Bahrain", location="Sakhir", api_id="circuit-sakhir"
        )
        self.april = Weekend.objects.create(
            circuit=circuit, event_name="Bahrain Grand Prix", round_number=4, season=2026,
            race_start=datetime(2026, 4, 12, 15, tzinfo=self.UTC),
        )
        self.october = Weekend.objects.create(
            circuit=circuit, event_name="Bahrain Grand Prix", round_number=16, season=2026,
            race_start=datetime(2026, 10, 4, 12, tzinfo=self.UTC),
        )
        championship = Championship.objects.create(name="Coppa", year=2026)
        self.player = ChampionshipPlayer.objects.create(
            user=get_user_model().objects.create_user(
                username="rich", email="rich@example.com", password="x"
            ),
            championship=championship,
            league=League.objects.create(championship=championship, name="Unica"),
            player_name="rich",
        )

    def _meeting(self, day_from, day_to, is_cancelled, name="Bahrain Grand Prix"):
        return {
            "name": name,
            "start": datetime(*day_from, tzinfo=self.UTC),
            "end": datetime(*day_to, 18, tzinfo=self.UTC),
            "is_cancelled": is_cancelled,
        }

    def _sync(self, meetings, **options):
        out = StringIO()
        with patch(f"{self.COMMAND}.get_meetings", return_value=meetings):
            call_command("sync_cancelled_weekends", season=2026, stdout=out, **options)
        return out.getvalue()

    def _state(self):
        self.april.refresh_from_db()
        self.october.refresh_from_db()
        self.player.refresh_from_db()
        return (
            self.april.deleted_at is not None,
            self.october.deleted_at is not None,
            self.player.available_credit,
        )

    def test_cancelled_meeting_marks_the_weekend_of_its_dates(self):
        self._sync([
            self._meeting((2026, 4, 10), (2026, 4, 12), True),
            self._meeting((2026, 10, 2), (2026, 10, 4), False),
        ])

        self.assertEqual(
            self._state(), (True, False, 2000 - rules.CANCELLED_GP_CREDIT)
        )

    def test_flag_gone_recovers_the_weekend(self):
        self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), True)])
        self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), False)])

        self.assertEqual(self._state(), (False, False, 2000))

    def test_race_moved_by_some_hours_still_matches(self):
        # Miami 2026: planned at 20:00 UTC, OpenF1 meeting ends at 19:00
        self.april.race_start = datetime(2026, 4, 12, 20, tzinfo=self.UTC)
        self.april.save(update_fields=["race_start"])
        meeting = self._meeting((2026, 4, 10), (2026, 4, 12), True)
        meeting["end"] = datetime(2026, 4, 12, 19, tzinfo=self.UTC)

        self._sync([meeting])

        self.assertEqual(
            self._state(), (True, False, 2000 - rules.CANCELLED_GP_CREDIT)
        )

    def test_meeting_without_weekend_is_only_reported(self):
        out = self._sync([self._meeting((2026, 5, 1), (2026, 5, 3), False, name="Miami Grand Prix")])

        self.assertIn("Miami Grand Prix (01/05) has no weekend in the calendar", out)
        self.assertEqual(self._state(), (False, False, 2000))

    def test_dry_run_rolls_back_weekends_and_credits(self):
        with self.assertRaises(transaction.TransactionManagementError):
            self._sync([self._meeting((2026, 4, 10), (2026, 4, 12), True)], dry_run=True)

        self.assertEqual(self._state(), (False, False, 2000))

    def test_openf1_locked_fails_the_command(self):
        from fantaApp.services.sources.base import ResultsNotAvailable

        with patch(f"{self.COMMAND}.get_meetings", side_effect=ResultsNotAvailable("locked")):
            with self.assertRaises(CommandError):
                call_command("sync_cancelled_weekends", season=2026, stdout=StringIO())

    def test_get_meetings_skips_the_tests(self):
        from fantaApp.services.sources import openF1Source

        rows = [
            {"meeting_name": "Pre-Season Testing", "date_start": "2026-02-11T07:00:00+00:00",
             "date_end": "2026-02-13T16:00:00+00:00", "is_cancelled": False},
            {"meeting_name": "Bahrain Grand Prix", "date_start": "2026-04-10T11:30:00+00:00",
             "date_end": "2026-04-12T17:00:00+00:00", "is_cancelled": True},
        ]
        response = Mock(status_code=200, json=Mock(return_value=rows))
        with patch(f"{openF1Source.__name__}._get", return_value=response):
            meetings = openF1Source.get_meetings(2026)

        self.assertEqual(
            meetings,
            [{
                "name": "Bahrain Grand Prix",
                "start": datetime(2026, 4, 10, 11, 30, tzinfo=self.UTC),
                "end": datetime(2026, 4, 12, 17, tzinfo=self.UTC),
                "is_cancelled": True,
            }],
        )


class EventProcessingServiceTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        circuit = Circuit.objects.create(
            name="Monza",
            country="Italy",
            location="Monza",
            api_id="circuit-monza",
        )
        self.weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="Italian GP",
            round_number=14,
            season=2026,
            weekend_type="sprint",
        )
        self.sprint_qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="sprint"
        )
        self.sprint_race = Race.objects.create(weekend=self.weekend, type="sprint")
        self.qualifying = Qualifying.objects.create(
            weekend=self.weekend, type="regular"
        )
        self.race = Race.objects.create(weekend=self.weekend, type="regular")

    def _status(self, *, event, status=Status.PENDING, hours_ago=1, attempts=0):
        field = "race" if isinstance(event, Race) else "qualifying"
        return EventProcessingStatus.objects.create(
            **{field: event},
            status=status,
            eligible_after=self.now - timedelta(hours=hours_ago),
            attempts=attempts,
        )

    def test_eligible_statuses_filters_by_status_and_date_in_chronological_order(self):
        self._status(event=self.sprint_race, status=Status.PROCESSED, hours_ago=4)
        race_status = self._status(
            event=self.race, status=Status.WAITING_FOR_RESULTS, hours_ago=2
        )
        qualifying_status = self._status(event=self.qualifying, hours_ago=3)
        self._status(event=self.sprint_qualifying, hours_ago=-1)

        self.assertEqual(
            list(ep.eligible_events(self.now)),
            [qualifying_status, race_status],
        )

    def test_qualifying_ready_requires_processed_qualifying_of_same_type(self):
        qualifying_status = self._status(event=self.qualifying)

        self.assertFalse(ep.qualifying_ready(self.race))

        qualifying_status.status = Status.PROCESSED
        qualifying_status.save(update_fields=["status"])
        self.assertTrue(ep.qualifying_ready(self.race))
        self.assertFalse(ep.qualifying_ready(self.sprint_race))

    def test_mark_waiting_never_turns_into_error(self):
        # An event resumed after an ERROR may already have many attempts
        event_status = self._status(event=self.race, status=Status.ERROR, attempts=32)

        result = ep.mark(event_status, status=Status.WAITING_FOR_RESULTS, now=self.now)
        event_status.refresh_from_db()
        self.assertEqual(result, Status.WAITING_FOR_RESULTS)
        self.assertEqual(event_status.status, Status.WAITING_FOR_RESULTS)
        self.assertEqual(event_status.attempts, 33)
        self.assertEqual(event_status.last_attempt_at, self.now)
        self.assertEqual(event_status.last_error, "")

    def test_mark_records_error_and_processed(self):
        event_status = self._status(event=self.qualifying, attempts=5)

        ep.mark(event_status, status=Status.ERROR, now=self.now, error="boom")
        event_status.refresh_from_db()
        self.assertEqual(event_status.status, Status.ERROR)
        self.assertEqual(event_status.last_error, "boom")
        self.assertEqual(event_status.attempts, 6)

        ep.mark(event_status, status=Status.PROCESSED, now=self.now)
        event_status.refresh_from_db()
        self.assertEqual(event_status.status, Status.PROCESSED)
        self.assertEqual(event_status.last_error, "")

    def _next_pair(self):
        out = StringIO()
        call_command("next_pair_events", stdout=out)
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def test_next_pair_events_returns_oldest_unprocessed_pair(self):
        self._status(event=self.sprint_qualifying, status=Status.PROCESSED, hours_ago=30)
        self._status(event=self.sprint_race, status=Status.PROCESSED, hours_ago=20)
        quali = self._status(event=self.qualifying, status=Status.ERROR, hours_ago=10)
        # race still in the future: the planner must see it to wait for it
        race = self._status(event=self.race, hours_ago=-12)

        pair = self._next_pair()

        self.assertEqual(pair["qualifying"]["status_id"], quali.id)
        self.assertEqual(pair["qualifying"]["status"], Status.ERROR)
        self.assertEqual(pair["race"]["status_id"], race.id)
        self.assertEqual(pair["race"]["type"], "regular")

    def test_next_pair_events_exits_99_when_everything_is_processed(self):
        self._status(event=self.qualifying, status=Status.PROCESSED)
        self._status(event=self.race, status=Status.PROCESSED)

        with self.assertRaises(CommandError) as ctx:
            call_command("next_pair_events", stdout=StringIO())
        self.assertEqual(ctx.exception.returncode, 99)

    def test_cancelled_weekend_is_never_planned_nor_processed(self):
        # #161: no results will ever come, the DAG must not wait for them
        self._status(event=self.qualifying, hours_ago=2)
        self._status(event=self.race)
        self.weekend.deleted_at = self.now
        self.weekend.save(update_fields=["deleted_at"])

        self.assertEqual(list(ep.eligible_events(self.now)), [])
        with self.assertRaises(CommandError) as ctx:
            call_command("next_pair_events", stdout=StringIO())
        self.assertEqual(ctx.exception.returncode, 99)


class InsertSprintQualifyingResultTests(TestCase):
    COMMAND = "fantaApp.management.commands.insert_quali_result"

    def setUp(self):
        circuit = Circuit.objects.create(
            name="Marina Bay", country="Singapore", location="Singapore", api_id="marina_bay"
        )
        weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="Singapore GP",
            round_number=17,
            season=2026,
            weekend_type="sprint",
        )
        Qualifying.objects.create(weekend=weekend, type="sprint")

    def _run(self):
        call_command(
            "insert_quali_result", season=2026, round=17, type="sprint", stdout=StringIO()
        )

    def test_sprint_asks_openf1_for_sprint_qualifying(self):
        with patch(f"{self.COMMAND}.get_qualifying_result", return_value=[]) as get:
            self._run()
        self.assertEqual(get.call_args.args[1], "Sprint Qualifying")

    def test_sprint_not_available_means_retry_later(self):
        from fantaApp.services.sources.base import ResultsNotAvailable

        with patch(f"{self.COMMAND}.get_qualifying_result", side_effect=ResultsNotAvailable):
            with self.assertRaises(CommandError) as ctx:
                self._run()
        self.assertEqual(ctx.exception.returncode, 3)


class OpenF1RaceResultTests(TestCase):
    """Shape of OpenF1 session_result/laps rows, as seen for Singapore 2026."""

    SOURCE = "fantaApp.services.sources.openF1Source"
    FLAGS = {"dnf": False, "dns": False, "dsq": False}
    SESSION_RESULT = [
        {"position": 1, "driver_number": 3, "points": 25.0, **FLAGS, "gap_to_leader": 0},
        {"position": 2, "driver_number": 11, "points": 0.0, **FLAGS, "gap_to_leader": "+1 LAP"},
        {"position": 3, "driver_number": 23, "points": 0.0, **FLAGS, "dnf": True, "gap_to_leader": None},
        {"position": None, "driver_number": 18, "points": 0.0, **FLAGS, "dnf": True, "gap_to_leader": None},
        {"position": None, "driver_number": 5, "points": 0.0, **FLAGS, "dsq": True, "gap_to_leader": None},
    ]
    LAPS = [
        {"driver_number": 3, "lap_number": 1, "lap_duration": None},
        {"driver_number": 3, "lap_number": 2, "lap_duration": 95.5},
        {"driver_number": 3, "lap_number": 3, "lap_duration": 94.25},
    ]

    def test_maps_positions_status_and_fastest_lap(self):
        from fantaApp.services.sources import openF1Source

        rows = {"session_result": self.SESSION_RESULT, "laps": self.LAPS}
        with patch(f"{self.SOURCE}._session_key", return_value=1), \
             patch(f"{self.SOURCE}._fetch", side_effect=lambda endpoint, _: [dict(r) for r in rows[endpoint]]):
            results = openF1Source.get_race_result(2026, "Race", None)

        self.assertEqual(
            [(r["driver_number"], r["position"], r["status"]) for r in results],
            [(3, 1, "Finished"), (11, 2, "Lapped"), (23, 3, "Retired"), (18, 4, "Retired"), (5, 5, "Disqualified")],
        )
        self.assertEqual(results[0]["points"], 25)
        self.assertEqual((results[0]["best_lap"], results[0]["fast_lap"]), (3, timedelta(seconds=94.25)))
        self.assertIsNone(results[1]["fast_lap"])

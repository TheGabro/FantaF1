"""
Management command: `python manage.py sync_cancelled_weekends --season <year> [--dry-run]`

Reads the OpenF1 meetings of the season and marks as cancelled (Weekend.deleted_at)
the weekends OpenF1 flags with is_cancelled, or unmarks them when the flag is gone.
Then aligns the players' credits with the `apply_cancelled_gp_credits` command (#161).

A meeting is matched to the weekend whose race day (UTC) falls inside the meeting
days: the name is not enough, in 2026 there are two "Bahrain Grand Prix". Days, not
times: the calendar keeps the planned start, OpenF1 the actual one (Miami 2026
started 3 hours early and its meeting ends before the planned start).

A meeting with no weekend (e.g. a Grand Prix moved to another date) is only
reported: handle it by hand.
"""

from datetime import timezone as dt_timezone

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from fantaApp.models import Weekend
from fantaApp.services.sources.base import ResultsNotAvailable
from fantaApp.services.sources.openF1Source import get_meetings


def _day(moment):
    return moment.astimezone(dt_timezone.utc).date()


class Command(BaseCommand):
    help = "Mark the cancelled Grand Prix from OpenF1 and align the players' credits"

    def add_arguments(self, parser):
        parser.add_argument("--season", type=int, required=True)
        parser.add_argument(
            "--dry-run",  # it's a boolean flag, if present it will roll back at the end
            action="store_true",
            help="Execute command without final commit",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        season = options["season"]
        try:
            meetings = get_meetings(season)
        except ResultsNotAvailable as error:
            # OpenF1 is locked during live sessions: the next run will retry
            raise CommandError(str(error))

        weekends = [
            w for w in Weekend.objects.filter(season=season) if w.race_start is not None
        ]
        for meeting in meetings:
            weekend = next(
                (
                    w
                    for w in weekends
                    if _day(meeting["start"]) <= _day(w.race_start) <= _day(meeting["end"])
                ),
                None,
            )
            if weekend is None:
                if not meeting["is_cancelled"]:
                    self.stdout.write(
                        self.style.WARNING(
                            f"• {meeting['name']} ({meeting['start']:%d/%m}) "
                            "has no weekend in the calendar"
                        )
                    )
                continue

            if meeting["is_cancelled"] == (weekend.deleted_at is not None):
                continue
            weekend.deleted_at = timezone.now() if meeting["is_cancelled"] else None
            weekend.save(update_fields=["deleted_at"])
            action = "cancelled" if meeting["is_cancelled"] else "recovered"
            self.stdout.write(f"• {weekend}: {action}")

        # Same transaction: a dry run rolls the credits back too
        call_command("apply_cancelled_gp_credits", season=season, stdout=self.stdout)

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry‑run active: volontary rollback"))
            raise transaction.TransactionManagementError(
                "Dry‑run — transaction rollback"
            )

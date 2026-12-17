"""
Management command: `python manage.py apply_cancelled_gp_credits --season <year> [--dry-run]`

Aligns the players' credits with the cancelled Grand Prix of the season
(Weekend.deleted_at) through `apply_cancelled_gp_credits` of the services layer.
Run it after marking or unmarking a cancelled Grand Prix by hand.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from fantaApp.services.credit_consolidation import apply_cancelled_gp_credits


class Command(BaseCommand):
    help = "Take or give back the cancelled Grand Prix credits of a season"

    def add_arguments(self, parser):
        parser.add_argument("--season", type=int, required=True)
        parser.add_argument(
            "--dry-run",  # it's a boolean flag, if present it will roll back at the end
            action="store_true",
            help="Execute command without final commit",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        changes = apply_cancelled_gp_credits(season=options["season"])
        for player, old_credit, new_credit in changes:
            self.stdout.write(
                f"• {player.player_name} ({player.championship}): {old_credit} -> {new_credit}"
            )
        self.stdout.write(self.style.SUCCESS(f"Players updated: {len(changes)}"))

        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry‑run active: volontary rollback"))
            raise transaction.TransactionManagementError(
                "Dry‑run — transaction rollback"
            )

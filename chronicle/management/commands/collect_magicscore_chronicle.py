"""Collect canonical Magicscore project milestones."""

from django.core.management.base import BaseCommand, CommandError

from chronicle.services.collector import collect_chronicle_events


class Command(BaseCommand):
    help = "Collect idempotent Magicscore Chronicle milestones"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Preview events without database writes")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        result = collect_chronicle_events(dry_run=dry_run)
        self.stdout.write("MAGICSCORE CHRONICLE COLLECTION" + (" (DRY RUN)" if dry_run else ""))
        totals = {key: 0 for key in ("created", "updated", "would_create", "would_update",
                                     "already_exists", "skipped", "errors")}
        for name, section in result.items():
            self.stdout.write(f"\n{name} milestones:")
            for key in totals:
                values = getattr(section, key)
                totals[key] += len(values)
                self.stdout.write(f"  {key}: {len(values)}")
                if key in ("would_create", "would_update", "errors"):
                    for value in values:
                        self.stdout.write(f"    {value}")
        self.stdout.write("\nTOTAL:")
        for key, value in totals.items():
            self.stdout.write(f"  {key}: {value}")
        if totals["errors"]:
            raise CommandError("Chronicle collection had errors; see sections above")

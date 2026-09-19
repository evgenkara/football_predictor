"""Generate reviewable community copy; never publish it."""

from django.core.management.base import BaseCommand, CommandError

from chronicle.services.draft_generator import generate_pending_community_drafts


class Command(BaseCommand):
    help = "Generate deterministic drafts for PUBLIC Chronicle entries and ACTIVE threads"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Preview without writing")
        parser.add_argument("--event-key", help="Generate one Chronicle event")
        parser.add_argument("--platform", help="Limit to a platform slug")
        parser.add_argument("--thread", type=int, help="Limit to a thread ID")
        parser.add_argument("--force", action="store_true", help="Regenerate DRAFT or SKIPPED records only")

    def handle(self, *args, **options):
        try:
            result = generate_pending_community_drafts(
                event_key=options["event_key"], platform=options["platform"],
                thread_id=options["thread"], dry_run=options["dry_run"], force=options["force"])
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("MAGICSCORE COMMUNITY DRAFT GENERATION" +
                          (" (DRY RUN)" if options["dry_run"] else ""))
        self.stdout.write(f"eligible entries: {result.eligible_entries}")
        self.stdout.write(f"active threads: {result.active_threads}")
        for counts in result.by_thread.values():
            self.stdout.write(f"\n{counts['thread']}:")
            for key in ("created", "would_create", "updated", "would_update", "existing", "skipped"):
                self.stdout.write(f"  {key}: {counts[key]}")
        self.stdout.write("\nTOTAL")
        for key in ("created", "would_create", "updated", "would_update", "existing", "skipped"):
            self.stdout.write(f"  {key}: {result.totals.get(key, 0)}")

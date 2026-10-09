import json

from django.core.management.base import BaseCommand, CommandError

from provider_data.services.scheduler import AdaptiveCollectionScheduler


class Command(BaseCommand):
    help = "Read-only adaptive provider queue plan. Never performs HTTP requests."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit < 1 or limit > 10000:
            raise CommandError("--limit must be between 1 and 10000")
        rows = AdaptiveCollectionScheduler().plan(limit=limit)
        payload = [
            {
                "task_id": row.task_id,
                "provider": row.provider,
                "endpoint": row.endpoint,
                "capability": row.capability,
                "lane": row.lane,
                "score": [str(value) for value in row.score],
                "allowed": row.allowed,
                "reason": row.reason,
                "remaining_units": row.remaining_units,
                "reset_at": row.reset_at.isoformat() if row.reset_at else None,
            }
            for row in rows
        ]
        self.stdout.write(json.dumps({"dry_run": True, "tasks": payload}, indent=2))

import json

from django.core.management.base import BaseCommand, CommandError

from provider_data.services.executor import ProviderTaskExecutor
from provider_data.services.scheduler import AdaptiveCollectionScheduler


class Command(BaseCommand):
    help = "Explicitly execute due tasks from the shared provider queue."

    def add_arguments(self, parser):
        parser.add_argument("--task-limit", type=int, default=100)
        parser.add_argument("--worker-id", default="provider-queue-worker")

    def handle(self, *args, **options):
        limit = options["task_limit"]
        if limit < 1 or limit > 10000:
            raise CommandError("--task-limit must be between 1 and 10000")
        executor = ProviderTaskExecutor()
        executed = []
        for row in AdaptiveCollectionScheduler().plan(limit=limit):
            if not row.allowed:
                continue
            try:
                task, reservation, snapshot = executor.execute(
                    row.task_id,
                    worker_id=options["worker_id"],
                )
                task.refresh_from_db(fields=["status"])
                executed.append({
                    "task_id": task.pk,
                    "reservation_id": reservation.pk,
                    "snapshot_id": snapshot.pk,
                    "status": task.status,
                })
            except Exception as exc:
                executed.append({
                    "task_id": row.task_id,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}"[:1000],
                })
        self.stdout.write(json.dumps({"executed": executed}, indent=2))

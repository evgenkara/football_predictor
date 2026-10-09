import json

from django.core.management.base import BaseCommand, CommandError

from provider_data.services.autonomous_planner import AutonomousCollectionPlanner
from provider_data.services.executor import ProviderTaskExecutor
from provider_data.services.scheduler import AdaptiveCollectionScheduler


class Command(BaseCommand):
    help = (
        "Discover provider data gaps, create deduplicated tasks, and optionally "
        "execute them. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument("--past-days", type=int, default=365)
        parser.add_argument("--future-days", type=int, default=14)
        parser.add_argument("--match-limit", type=int, default=500)
        parser.add_argument("--task-limit", type=int, default=100)
        parser.add_argument("--commit-plan", action="store_true")
        parser.add_argument("--execute", action="store_true")
        parser.add_argument("--worker-id", default="provider-cycle")

    def handle(self, *args, **options):
        for key in ("past_days", "future_days", "match_limit", "task_limit"):
            if options[key] < 0 or options[key] > 10000:
                raise CommandError(f"invalid --{key.replace('_', '-')}")
        if options["execute"] and not options["commit_plan"]:
            raise CommandError("--execute requires --commit-plan")
        result = AutonomousCollectionPlanner().plan(
            past_days=options["past_days"],
            future_days=options["future_days"],
            limit=options["match_limit"],
            commit=options["commit_plan"],
        )
        executed = []
        if options["execute"]:
            scheduler = AdaptiveCollectionScheduler()
            executor = ProviderTaskExecutor()
            cycle_task_ids = [
                row["task_id"] for row in result.tasks
                if row.get("status") == "created"
            ]
            for row in scheduler.plan(
                limit=options["task_limit"], task_ids=cycle_task_ids,
            ):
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
                    # Executor has already persisted retry/blocked state and
                    # request accounting. One provider failure must not starve
                    # unrelated due work in the same cycle.
                    executed.append({
                        "task_id": row.task_id,
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}"[:1000],
                    })
        payload = {
            "dry_run": not options["commit_plan"],
            "execute": options["execute"],
            "scanned_matches": result.scanned_matches,
            "gaps": result.gaps,
            "selected": result.selected,
            "created": result.created,
            "existing": result.existing,
            "blocked": result.blocked,
            "quota_estimate": result.quota_estimate,
            "tasks": result.tasks,
            "executed": executed,
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))

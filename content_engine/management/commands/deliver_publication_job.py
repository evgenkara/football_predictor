"""Explicit one-shot publication delivery through the CP-005 worker contract."""

import json
import re

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from content_engine.delivery.errors import AdapterConfigurationError
from content_engine.delivery.runtime import build_publication_delivery_registry
from content_engine.delivery.worker import (
    DELIVERY_RETRY_POLICY,
    _is_due,
    process_publication_job,
)
from content_engine.models import DeliveryAttempt, PublicationJob


SAFE_CLASSIFICATIONS = frozenset({
    "adapter", "configuration", "capability", "transient", "permanent",
    "uncertain_delivery", "retry_exhausted", "artifact_validation", "internal_failure",
})

SAFE_EXTERNAL_ID_PATTERNS = {
    PublicationJob.Destination.INSTAGRAM: r"[0-9]{1,255}",
    PublicationJob.Destination.FACEBOOK: r"[0-9]{1,255}",
    PublicationJob.Destination.YOUTUBE: r"[A-Za-z0-9_-]{11}",
}


class Command(BaseCommand):
    help = "Deliver exactly one existing due publication job with explicit live confirmation."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("job_id", type=int)
        parser.add_argument("--confirm-live-delivery", action="store_true")

    def handle(self, *args, **options):
        summary = {"job_id": options["job_id"], "outcome": "rejected", "final_status": "unknown"}
        classification = None
        try:
            classification = self._deliver(options, summary)
        except AdapterConfigurationError:
            classification = "configuration"
        except Exception:
            # Never render exception text or chain (including with --traceback).
            classification = "internal_failure"
        if classification:
            summary["error_classification"] = classification
            raise CommandError(json.dumps(summary, sort_keys=True))
        self.stdout.write(json.dumps(summary, sort_keys=True))

    def _deliver(self, options, summary):
        if not options["confirm_live_delivery"]:
            return "confirmation_required"
        job = PublicationJob.objects.filter(pk=options["job_id"]).first()
        if job is None:
            return "job_not_found"
        summary["final_status"] = (
            job.status if job.status in PublicationJob.Status.values else "unknown"
        )
        if not _is_due(job, timezone.now()) or job.attempt_count >= DELIVERY_RETRY_POLICY.max_attempts:
            return "job_not_processable"

        registry = build_publication_delivery_registry()
        if not registry.contains(job.destination):
            return "delivery_disabled"
        summary["outcome"] = "unknown"
        summary["final_status"] = "unknown"
        # CP-005 rechecks eligibility atomically and owns claim/retry/idempotency.
        result = process_publication_job(job.pk, registry)
        job.refresh_from_db()
        summary["outcome"] = result.outcome
        summary["final_status"] = job.status if job.status in PublicationJob.Status.values else "unknown"
        if result.outcome == "published":
            # Only echo the destination's allowlisted identity, never arbitrary text/URLs.
            pattern = SAFE_EXTERNAL_ID_PATTERNS.get(job.destination)
            if pattern and re.fullmatch(pattern, job.external_post_id):
                summary["external_post_id"] = job.external_post_id
        elif result.outcome in {"failed", "retry_scheduled"}:
            attempt = DeliveryAttempt.objects.get(
                pk=result.delivery_attempt_id, publication_job_id=job.pk,
            )
            classification = attempt.error_classification
            return classification if classification in SAFE_CLASSIFICATIONS else "internal_failure"
        elif result.outcome == "skipped":
            return "job_not_claimed"
        return None

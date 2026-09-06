import socket
import uuid
from dataclasses import FrozenInstanceError, replace
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from content_engine.delivery import (
    DELIVERY_LEASE_DURATION,
    DELIVERY_RETRY_POLICY,
    AdapterCapabilities,
    AdapterCapabilityError,
    AdapterConfigurationError,
    AdapterDeliveryResult,
    AdapterPermanentError,
    AdapterTransientError,
    PlatformAdapterRegistry,
    PublicationClaimError,
    PublicationClaimOwnershipError,
    RecordingPlatformAdapter,
    claim_due_publication,
    finalize_publication_failure,
    finalize_publication_success,
    find_due_publications,
    process_due_publications,
    process_publication_job,
    recover_stale_publication_claims,
)
from content_engine.models import ContentItem, DeliveryAttempt, PublicationJob
from content_engine.services.publications import (
    approve_publication_job,
    create_publication_job,
    schedule_publication_job,
    submit_publication_job_for_review,
)
from tests.safe.test_content_publications import NOW, PublicationFixtureMixin


class DeterministicAdapter:
    def __init__(
        self,
        *,
        destination,
        placements,
        media_kinds,
        error=None,
        external_url=None,
        result=None,
    ):
        self.destination = destination
        self._capabilities = AdapterCapabilities(
            destination=destination,
            supported_placements=placements,
            supported_media_kinds=media_kinds,
        )
        self.error = error
        self.external_url = external_url
        self.result = result
        self.invocations = []

    def capabilities(self):
        return self._capabilities

    def publish(self, package):
        self.invocations.append(package)
        if self.error is not None:
            raise self.error
        if self.result is not None:
            return self.result
        return AdapterDeliveryResult(
            destination=self.destination,
            success=True,
            external_publication_id=f"remote:{package.idempotency_key}",
            external_url=self.external_url,
            provider_status="published",
        )


class PublicationWorkerFixtureMixin(PublicationFixtureMixin):
    def schedule_video(
        self,
        suffix,
        *,
        scheduled_for=NOW,
        destination=PublicationJob.Destination.INSTAGRAM,
        placement=PublicationJob.Placement.REEL,
    ):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, suffix)
        render = self.create_video(item, suffix)
        job = create_publication_job(
            content_item=item,
            artifact=render,
            destination=destination,
            placement=placement,
            visibility="private" if destination == "youtube" else None,
        )
        job = submit_publication_job_for_review(job)
        job = approve_publication_job(job, approved_at=NOW - timedelta(hours=1))
        return render, schedule_publication_job(job, scheduled_for=scheduled_for)

    @staticmethod
    def registry(*adapters):
        registry = PlatformAdapterRegistry()
        for adapter in adapters:
            registry.register(adapter)
        return registry

    @staticmethod
    def recording(destination=PublicationJob.Destination.INSTAGRAM):
        placement = {
            PublicationJob.Destination.INSTAGRAM: PublicationJob.Placement.REEL,
            PublicationJob.Destination.FACEBOOK: PublicationJob.Placement.REEL,
            PublicationJob.Destination.TIKTOK: PublicationJob.Placement.VIDEO,
            PublicationJob.Destination.YOUTUBE: PublicationJob.Placement.SHORT,
        }[destination]
        return RecordingPlatformAdapter(
            destination=destination,
            supported_placements={placement},
            supported_media_kinds={PublicationJob.MediaKind.VIDEO},
        )

    @staticmethod
    def raising(destination, error, *, placements=None):
        default_placement = {
            PublicationJob.Destination.INSTAGRAM: PublicationJob.Placement.REEL,
            PublicationJob.Destination.FACEBOOK: PublicationJob.Placement.REEL,
            PublicationJob.Destination.TIKTOK: PublicationJob.Placement.VIDEO,
            PublicationJob.Destination.YOUTUBE: PublicationJob.Placement.SHORT,
        }[destination]
        return DeterministicAdapter(
            destination=destination,
            placements=placements or {default_placement},
            media_kinds={PublicationJob.MediaKind.VIDEO},
            error=error,
        )


class DuePublicationTests(PublicationWorkerFixtureMixin, TestCase):
    def test_due_selection_boundaries_states_ordering_and_limit(self):
        _, past = self.schedule_video(
            "due-past", scheduled_for=NOW - timedelta(minutes=2)
        )
        _, first_now = self.schedule_video("due-now-first")
        _, second_now = self.schedule_video("due-now-second")
        _, future = self.schedule_video(
            "due-future", scheduled_for=NOW + timedelta(seconds=1)
        )
        _, retry_future = self.schedule_video("retry-future")
        PublicationJob.objects.filter(pk=retry_future.pk).update(
            status=PublicationJob.Status.RETRY_WAIT,
            next_attempt_at=NOW + timedelta(seconds=1),
        )
        _, retry_now = self.schedule_video("retry-now")
        PublicationJob.objects.filter(pk=retry_now.pk).update(
            status=PublicationJob.Status.RETRY_WAIT,
            next_attempt_at=NOW,
        )
        _, terminal = self.schedule_video("due-terminal")
        PublicationJob.objects.filter(pk=terminal.pk).update(
            status=PublicationJob.Status.FAILED
        )
        _, _, draft = self.create_video_job("due-draft")
        _, _, ready = self.create_video_job("due-ready")
        ready = submit_publication_job_for_review(ready)
        _, _, approved = self.create_video_job("due-approved")
        approved = submit_publication_job_for_review(approved)
        approved = approve_publication_job(approved, approved_at=NOW)
        _, cancelled = self.schedule_video("due-cancelled")
        PublicationJob.objects.filter(pk=cancelled.pk).update(
            status=PublicationJob.Status.CANCELLED
        )
        _, publishing = self.schedule_video("due-publishing")
        PublicationJob.objects.filter(pk=publishing.pk).update(
            status=PublicationJob.Status.PUBLISHING
        )
        _, published = self.schedule_video("due-published")
        PublicationJob.objects.filter(pk=published.pk).update(
            status=PublicationJob.Status.PUBLISHED,
            published_at=NOW,
        )

        due = find_due_publications(now=NOW, limit=4)

        self.assertEqual(
            [job.pk for job in due],
            [past.pk, first_now.pk, second_now.pk, retry_now.pk],
        )
        self.assertNotIn(future.pk, [job.pk for job in due])
        self.assertNotIn(retry_future.pk, [job.pk for job in due])
        self.assertNotIn(terminal.pk, [job.pk for job in due])
        self.assertNotIn(draft.pk, [job.pk for job in due])
        self.assertNotIn(ready.pk, [job.pk for job in due])
        self.assertNotIn(approved.pk, [job.pk for job in due])
        self.assertNotIn(cancelled.pk, [job.pk for job in due])
        self.assertNotIn(publishing.pk, [job.pk for job in due])
        self.assertNotIn(published.pk, [job.pk for job in due])

    def test_due_query_limit_is_governed(self):
        with self.assertRaises(ValidationError):
            find_due_publications(now=NOW, limit=101)
        with self.assertRaises(ValidationError):
            find_due_publications(now=NOW, limit=0)


class PublicationClaimTests(PublicationWorkerFixtureMixin, TestCase):
    def test_claim_sets_lease_and_creates_first_started_attempt(self):
        _, job = self.schedule_video("claim")
        publication_key = job.publication_key
        scheduled_for = job.scheduled_for

        claimed = claim_due_publication(job.pk, now=NOW)
        job.refresh_from_db()
        attempt = job.delivery_attempts.get()

        self.assertEqual(job.status, PublicationJob.Status.PUBLISHING)
        self.assertEqual(job.delivery_claim_token, claimed.claim_token)
        self.assertEqual(job.delivery_claimed_at, NOW)
        self.assertEqual(job.delivery_lease_until, NOW + DELIVERY_LEASE_DURATION)
        self.assertEqual(job.attempt_count, 1)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.STARTED)
        self.assertEqual(attempt.attempt_number, 1)
        self.assertEqual(attempt.idempotency_key, publication_key)
        self.assertEqual(job.scheduled_for, scheduled_for)
        with self.assertRaises(FrozenInstanceError):
            claimed.attempt_number = 2

    def test_active_or_future_job_cannot_be_claimed(self):
        _, active = self.schedule_video("claim-active")
        claim_due_publication(active.pk, now=NOW)
        with self.assertRaises(PublicationClaimError):
            claim_due_publication(active.pk, now=NOW)

        _, future = self.schedule_video(
            "claim-future", scheduled_for=NOW + timedelta(seconds=1)
        )
        with self.assertRaises(PublicationClaimError):
            claim_due_publication(future.pk, now=NOW)
        self.assertEqual(future.delivery_attempts.count(), 0)


class PublicationSuccessTests(PublicationWorkerFixtureMixin, TestCase):
    def test_recording_success_persists_result_and_preserves_editorial_identity(self):
        _, job = self.schedule_video("success")
        scheduled_for = job.scheduled_for
        publication_key = job.publication_key
        adapter = self.recording()

        result = process_publication_job(job.pk, self.registry(adapter), now=NOW)
        job.refresh_from_db()
        attempt = job.delivery_attempts.get()

        self.assertEqual(result.outcome, "published")
        self.assertEqual(job.status, PublicationJob.Status.PUBLISHED)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.SUCCEEDED)
        self.assertEqual(job.external_post_id, attempt.external_publication_id)
        self.assertTrue(job.external_post_id.startswith("recording:instagram:"))
        self.assertEqual(job.published_at, NOW)
        self.assertEqual(job.scheduled_for, scheduled_for)
        self.assertEqual(job.publication_key, publication_key)
        self.assertIsNone(job.delivery_claim_token)
        self.assertIsNone(job.delivery_claimed_at)
        self.assertIsNone(job.delivery_lease_until)
        self.assertEqual(adapter.invocations[0].idempotency_key, publication_key)

        attempt.attempt_number = 2
        with self.assertRaises(ValidationError):
            attempt.save()
        attempt.refresh_from_db()
        attempt.provider_status = "changed"
        with self.assertRaises(ValidationError):
            attempt.save()

    def test_success_external_url_is_persisted(self):
        _, job = self.schedule_video("success-url")
        adapter = DeterministicAdapter(
            destination=PublicationJob.Destination.INSTAGRAM,
            placements={PublicationJob.Placement.REEL},
            media_kinds={PublicationJob.MediaKind.VIDEO},
            external_url="https://social.example/posts/123",
        )
        process_publication_job(job.pk, self.registry(adapter), now=NOW)
        job.refresh_from_db()
        attempt = job.delivery_attempts.get()
        self.assertEqual(job.external_url, "https://social.example/posts/123")
        self.assertEqual(attempt.external_url, job.external_url)
        self.assertEqual(attempt.provider_status, "published")

    def test_inconsistent_success_result_fails_closed(self):
        _, job = self.schedule_video("invalid-success")
        adapter = DeterministicAdapter(
            destination=PublicationJob.Destination.INSTAGRAM,
            placements={PublicationJob.Placement.REEL},
            media_kinds={PublicationJob.MediaKind.VIDEO},
            result=AdapterDeliveryResult(
                destination=PublicationJob.Destination.INSTAGRAM,
                success=False,
            ),
        )
        result = process_publication_job(job.pk, self.registry(adapter), now=NOW)
        job.refresh_from_db()
        self.assertEqual(result.outcome, "failed")
        self.assertEqual(job.status, PublicationJob.Status.FAILED)
        self.assertEqual(
            job.delivery_attempts.get().error_classification, "configuration"
        )

    def test_changed_pinned_artifact_fails_before_adapter_invocation(self):
        render, job = self.schedule_video("artifact-change")
        type(render).objects.filter(pk=render.pk).update(artifact_sha256="c3" * 32)
        adapter = self.recording()
        process_publication_job(job.pk, self.registry(adapter), now=NOW)
        job.refresh_from_db()
        self.assertEqual(job.status, PublicationJob.Status.FAILED)
        self.assertEqual(adapter.invocations, ())
        self.assertEqual(
            job.delivery_attempts.get().error_classification,
            "artifact_validation",
        )


class PublicationRetryTests(PublicationWorkerFixtureMixin, TestCase):
    def test_transient_failure_retries_only_when_due_with_same_identity(self):
        _, job = self.schedule_video("retry")
        adapter = self.raising(
            PublicationJob.Destination.INSTAGRAM,
            AdapterTransientError("temporary outage"),
        )
        registry = self.registry(adapter)
        publication_key = job.publication_key

        first_result = process_publication_job(job.pk, registry, now=NOW)
        job.refresh_from_db()
        first = job.delivery_attempts.get(attempt_number=1)
        expected_retry = NOW + timedelta(minutes=5)
        self.assertEqual(first_result.outcome, "retry_scheduled")
        self.assertEqual(first.status, DeliveryAttempt.Status.RETRYABLE_FAILURE)
        self.assertTrue(first.retryable)
        self.assertEqual(first.next_retry_at, expected_retry)
        self.assertEqual(job.status, PublicationJob.Status.RETRY_WAIT)
        self.assertEqual(job.next_attempt_at, expected_retry)

        early = process_publication_job(
            job.pk, registry, now=expected_retry - timedelta(microseconds=1)
        )
        self.assertEqual(early.outcome, "skipped")
        self.assertEqual(job.delivery_attempts.count(), 1)

        process_publication_job(job.pk, registry, now=expected_retry)
        job.refresh_from_db()
        second = job.delivery_attempts.get(attempt_number=2)
        self.assertEqual(second.idempotency_key, publication_key)
        self.assertEqual(job.attempt_count, 2)
        self.assertEqual(job.next_attempt_at, expected_retry + timedelta(minutes=15))
        self.assertEqual([p.idempotency_key for p in adapter.invocations], [publication_key] * 2)

    def test_retry_policy_and_exhaustion_stop_at_attempt_five(self):
        self.assertEqual(DELIVERY_RETRY_POLICY.max_attempts, 5)
        self.assertEqual(
            DELIVERY_RETRY_POLICY.backoff_delays,
            (
                timedelta(minutes=5),
                timedelta(minutes=15),
                timedelta(minutes=45),
                timedelta(hours=2),
            ),
        )
        _, job = self.schedule_video("exhaustion")
        registry = self.registry(
            self.raising(
                PublicationJob.Destination.INSTAGRAM,
                AdapterTransientError("still unavailable"),
            )
        )
        attempt_time = NOW
        for expected_attempt in range(1, 6):
            result = process_publication_job(job.pk, registry, now=attempt_time)
            job.refresh_from_db()
            self.assertEqual(job.attempt_count, expected_attempt)
            if job.next_attempt_at is not None:
                attempt_time = job.next_attempt_at

        self.assertEqual(result.outcome, "failed")
        self.assertEqual(job.status, PublicationJob.Status.FAILED)
        self.assertIsNone(job.next_attempt_at)
        self.assertEqual(job.delivery_attempts.count(), 5)
        final_attempt = job.delivery_attempts.get(attempt_number=5)
        self.assertEqual(final_attempt.status, DeliveryAttempt.Status.PERMANENT_FAILURE)
        self.assertEqual(final_attempt.error_classification, "retry_exhausted")

        skipped = process_publication_job(job.pk, registry, now=attempt_time)
        self.assertEqual(skipped.outcome, "skipped")
        self.assertEqual(job.delivery_attempts.count(), 5)


class PublicationFailureTests(PublicationWorkerFixtureMixin, TestCase):
    def test_typed_and_unexpected_failures_are_terminal_and_safe(self):
        cases = (
            (AdapterConfigurationError("missing credentials"), "configuration"),
            (AdapterCapabilityError("unsupported media"), "capability"),
            (AdapterPermanentError("remote rejected media"), "permanent"),
            (RuntimeError("token=super-secret provider exploded"), "internal_failure"),
        )
        for index, (error, classification) in enumerate(cases):
            with self.subTest(classification=classification):
                _, job = self.schedule_video(f"terminal-{index}")
                adapter = self.raising(PublicationJob.Destination.INSTAGRAM, error)
                result = process_publication_job(
                    job.pk, self.registry(adapter), now=NOW
                )
                job.refresh_from_db()
                attempt = job.delivery_attempts.get()
                self.assertEqual(result.outcome, "failed")
                self.assertEqual(job.status, PublicationJob.Status.FAILED)
                self.assertEqual(
                    attempt.status, DeliveryAttempt.Status.PERMANENT_FAILURE
                )
                self.assertEqual(attempt.error_classification, classification)
                self.assertIsNotNone(attempt.finished_at)
                self.assertLessEqual(len(attempt.error_message), 2_000)
                self.assertNotIn("super-secret", attempt.error_message)

    def test_missing_destination_in_nonempty_registry_is_terminal_configuration_error(self):
        _, job = self.schedule_video(
            "missing-destination",
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
        )
        registry = self.registry(self.recording(PublicationJob.Destination.INSTAGRAM))
        process_publication_job(job.pk, registry, now=NOW)
        job.refresh_from_db()
        self.assertEqual(job.status, PublicationJob.Status.FAILED)
        self.assertEqual(
            job.delivery_attempts.get().error_classification, "configuration"
        )

    def test_empty_registry_fails_before_claiming(self):
        _, job = self.schedule_video("empty-registry")
        with self.assertRaises(AdapterConfigurationError):
            process_due_publications(PlatformAdapterRegistry(), now=NOW)
        job.refresh_from_db()
        self.assertEqual(job.status, PublicationJob.Status.SCHEDULED)
        self.assertEqual(job.delivery_attempts.count(), 0)


class ClaimOwnershipAndRecoveryTests(PublicationWorkerFixtureMixin, TestCase):
    def test_wrong_claim_token_cannot_finalize_success_or_failure(self):
        _, job = self.schedule_video("wrong-token")
        claimed = claim_due_publication(job.pk, now=NOW)
        wrong_claim = replace(claimed, claim_token=uuid.uuid4())
        success = AdapterDeliveryResult(
            destination=job.destination,
            success=True,
            external_publication_id="remote:wrong-token-test",
        )

        with self.assertRaises(PublicationClaimOwnershipError):
            finalize_publication_success(wrong_claim, success, now=NOW)
        with self.assertRaises(PublicationClaimOwnershipError):
            finalize_publication_failure(
                wrong_claim, AdapterPermanentError("rejected"), now=NOW
            )

        job.refresh_from_db()
        attempt = job.delivery_attempts.get()
        self.assertEqual(job.status, PublicationJob.Status.PUBLISHING)
        self.assertEqual(job.delivery_claim_token, claimed.claim_token)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.STARTED)
        self.assertIsNone(attempt.finished_at)

    def test_expired_claim_becomes_uncertain_without_adapter_invocation(self):
        _, job = self.schedule_video("stale")
        claimed = claim_due_publication(job.pk, now=NOW)
        adapter = self.recording()

        recovery = recover_stale_publication_claims(
            now=claimed.lease_until, limit=10
        )
        job.refresh_from_db()
        attempt = job.delivery_attempts.get()

        self.assertEqual(recovery.recovered, 1)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.UNCERTAIN)
        self.assertEqual(attempt.error_classification, "uncertain_delivery")
        self.assertEqual(job.status, PublicationJob.Status.FAILED)
        self.assertIn("uncertain_delivery", job.last_error)
        self.assertIsNone(job.delivery_claim_token)
        self.assertEqual(adapter.invocations, ())
        replay = process_publication_job(
            job.pk,
            self.registry(adapter),
            now=claimed.lease_until,
        )
        self.assertEqual(
            replay.outcome,
            "skipped",
        )


class BatchAndDestinationIsolationTests(PublicationWorkerFixtureMixin, TestCase):
    def test_batch_continues_after_independent_permanent_failure(self):
        _, first = self.schedule_video("batch-first")
        _, second = self.schedule_video(
            "batch-second",
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
        )
        registry = self.registry(
            self.raising(
                PublicationJob.Destination.INSTAGRAM,
                AdapterPermanentError("rejected"),
            ),
            self.recording(PublicationJob.Destination.TIKTOK),
        )
        result = process_due_publications(registry, now=NOW)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(result.examined, 2)
        self.assertEqual(result.claimed, 2)
        self.assertEqual(result.failed, 1)
        self.assertEqual(result.published, 1)
        self.assertEqual(first.status, PublicationJob.Status.FAILED)
        self.assertEqual(second.status, PublicationJob.Status.PUBLISHED)

    def test_cross_platform_delivery_units_are_independent(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "cross-post")
        render = self.create_video(item, "cross-post")
        combinations = (
            (PublicationJob.Destination.INSTAGRAM, PublicationJob.Placement.REEL),
            (PublicationJob.Destination.FACEBOOK, PublicationJob.Placement.REEL),
            (PublicationJob.Destination.TIKTOK, PublicationJob.Placement.VIDEO),
            (PublicationJob.Destination.YOUTUBE, PublicationJob.Placement.SHORT),
        )
        jobs = {}
        for destination, placement in combinations:
            job = create_publication_job(
                content_item=item,
                artifact=render,
                destination=destination,
                placement=placement,
                visibility="private" if destination == "youtube" else None,
            )
            job = submit_publication_job_for_review(job)
            job = approve_publication_job(job, approved_at=NOW - timedelta(hours=1))
            jobs[destination] = schedule_publication_job(job, scheduled_for=NOW)

        registry = self.registry(
            self.recording(PublicationJob.Destination.INSTAGRAM),
            self.recording(PublicationJob.Destination.FACEBOOK),
            self.raising(
                PublicationJob.Destination.TIKTOK,
                AdapterTransientError("rate limited"),
            ),
            self.recording(PublicationJob.Destination.YOUTUBE),
        )
        result = process_due_publications(registry, now=NOW)
        for job in jobs.values():
            job.refresh_from_db()
        self.assertEqual(result.published, 3)
        self.assertEqual(result.retry_scheduled, 1)
        self.assertEqual(
            jobs[PublicationJob.Destination.TIKTOK].status,
            PublicationJob.Status.RETRY_WAIT,
        )
        for destination in (
            PublicationJob.Destination.INSTAGRAM,
            PublicationJob.Destination.FACEBOOK,
            PublicationJob.Destination.YOUTUBE,
        ):
            self.assertEqual(jobs[destination].status, PublicationJob.Status.PUBLISHED)

    def test_worker_paths_make_no_network_requests(self):
        _, success = self.schedule_video("offline-success")
        _, transient = self.schedule_video(
            "offline-retry",
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
        )
        _, stale = self.schedule_video(
            "offline-stale",
            destination=PublicationJob.Destination.YOUTUBE,
            placement=PublicationJob.Placement.SHORT,
        )
        claimed = claim_due_publication(stale.pk, now=NOW)
        registry = self.registry(
            self.recording(PublicationJob.Destination.INSTAGRAM),
            self.raising(
                PublicationJob.Destination.TIKTOK,
                AdapterTransientError("offline transient"),
            ),
            self.recording(PublicationJob.Destination.YOUTUBE),
        )
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            find_due_publications(now=NOW)
            process_due_publications(registry, now=NOW)
            recover_stale_publication_claims(now=claimed.lease_until)
        create_connection.assert_not_called()
        connect.assert_not_called()
        success.refresh_from_db()
        transient.refresh_from_db()
        stale.refresh_from_db()
        self.assertEqual(success.status, PublicationJob.Status.PUBLISHED)
        self.assertEqual(transient.status, PublicationJob.Status.RETRY_WAIT)
        self.assertEqual(stale.status, PublicationJob.Status.FAILED)

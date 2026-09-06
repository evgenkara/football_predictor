"""Offline one-shot command checks using the real CP-005 worker and SQLite."""

import json
import traceback
from contextlib import nullcontext
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.models import AdapterDeliveryResult
from content_engine.delivery.worker import DELIVERY_RETRY_POLICY, claim_due_publication
from content_engine.management.commands import deliver_publication_job as command
from content_engine.models import DeliveryAttempt, PublicationJob
from content_engine.delivery.instagram.client import Container
from tests.safe.test_instagram_foundation import TOKEN, SECRET
from tests.safe.test_instagram_live import HTTPFactory, Response, SIGNED_URL, client_for
from tests.safe.test_content_publications import NOW
from tests.safe.test_publication_worker import PublicationWorkerFixtureMixin


class DeliverPublicationJobTests(PublicationWorkerFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict('os.environ', {'INSTAGRAM_DELIVERY_ENABLED': 'true'}, clear=True))
        self.enterContext(patch.object(command.timezone, 'now', return_value=NOW))
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
                       for target in ('socket.create_connection', 'socket.getaddrinfo',
                                      'socket.socket.connect', 'socket.socket.connect_ex',
                                      'dotenv.load_dotenv')]
        self.addCleanup(self.assert_no_io)
        self.adapter = self.raising(PublicationJob.Destination.INSTAGRAM, None)
        self.adapter.result = AdapterDeliveryResult(
            destination='instagram', success=True, external_publication_id='17890000000001',
        )
        self.factory = self.enterContext(patch.object(
            command, 'build_publication_delivery_registry', return_value=self.registry(self.adapter),
        ))

    def assert_no_io(self):
        for guard in self.guards:
            guard.assert_not_called()

    def invoke(self, job_id, *, error=None, confirm=True):
        stdout, stderr = StringIO(), StringIO()
        args = [str(job_id)] + (['--confirm-live-delivery'] if confirm else [])
        if error:
            with self.assertRaises(CommandError) as caught:
                call_command('deliver_publication_job', *args, stdout=stdout, stderr=stderr)
            summary = json.loads(str(caught.exception))
            self.assertEqual(summary['error_classification'], error)
            self.assertIsNone(caught.exception.__context__)
            self.assertEqual(stdout.getvalue(), '')
        else:
            call_command('deliver_publication_job', *args, stdout=stdout, stderr=stderr)
            summary = json.loads(stdout.getvalue())
        self.assertEqual(stderr.getvalue(), '')
        self.assertEqual(summary['job_id'], job_id)
        return summary

    def test_confirmation_required_before_database_or_composition(self):
        with self.assertNumQueries(0):
            self.invoke(1, confirm=False, error='confirmation_required')
        self.factory.assert_not_called()

    def test_explicit_job_id_required(self):
        with self.assertRaises(CommandError):
            call_command('deliver_publication_job', '--confirm-live-delivery')
        self.factory.assert_not_called()

    def test_disabled_destination_fails_before_claim(self):
        _, job = self.schedule_video('disabled')
        self.factory.return_value = self.registry()
        with patch.object(command, 'process_publication_job') as worker:
            self.invoke(job.pk, error='delivery_disabled')
        worker.assert_not_called()
        job.refresh_from_db()
        self.assertEqual(job.status, 'scheduled')
        self.assertEqual(job.attempt_count, 0)
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_nonexistent_job(self):
        self.invoke(999999, error='job_not_found')
        self.factory.assert_not_called()

    def test_facebook_without_registered_adapter(self):
        _, job = self.schedule_video('facebook', destination=PublicationJob.Destination.FACEBOOK)
        self.invoke(job.pk, error='delivery_disabled')
        self.factory.assert_called_once_with()
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_non_processable_statuses(self):
        for status in PublicationJob.Status.values:
            if status in ('scheduled', 'retry_wait'):
                continue
            _, job = self.schedule_video(status)
            PublicationJob.objects.filter(pk=job.pk).update(status=status)
            with self.subTest(status=status):
                self.invoke(job.pk, error='job_not_processable')
        self.factory.assert_not_called()
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_due_times_and_attempt_ceiling(self):
        for index, fields in enumerate((
            {'scheduled_for': NOW + timedelta(seconds=1)},
            {'status': 'retry_wait', 'next_attempt_at': NOW + timedelta(seconds=1)},
            {'status': 'retry_wait', 'next_attempt_at': None},
            {'attempt_count': DELIVERY_RETRY_POLICY.max_attempts},
        )):
            _, job = self.schedule_video(f'not-due-{index}')
            PublicationJob.objects.filter(pk=job.pk).update(**fields)
            self.invoke(job.pk, error='job_not_processable')
        self.factory.assert_not_called()
        self.assertFalse(DeliveryAttempt.objects.exists())

    def test_success_processes_only_explicit_job_and_repeat_does_not_publish(self):
        _, other = self.schedule_video('other')
        _, job = self.schedule_video('explicit')
        count = PublicationJob.objects.count()
        summary = self.invoke(job.pk)
        self.assertEqual(summary, {
            'job_id': job.pk, 'outcome': 'published', 'final_status': 'published',
            'external_post_id': '17890000000001',
        })
        self.factory.assert_called_once_with()
        self.invoke(job.pk, error='job_not_processable')
        self.assertEqual(len(self.adapter.invocations), 1)
        self.assertEqual(PublicationJob.objects.count(), count)
        self.assertEqual(DeliveryAttempt.objects.count(), 1)
        attempt = DeliveryAttempt.objects.get(publication_job=job)
        self.assertEqual(attempt.idempotency_key, job.publication_key)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.SUCCEEDED)
        other.refresh_from_db()
        self.assertEqual(other.status, 'scheduled')

    def test_uncertain_is_terminal_without_retry_or_second_delivery(self):
        _, job = self.schedule_video('uncertain')
        self.adapter.error = AdapterUncertainError('synthetic remote uncertainty')
        summary = self.invoke(job.pk, error='uncertain_delivery')
        self.assertEqual(summary['final_status'], 'failed')
        self.assertEqual(summary['outcome'], 'failed')
        job.refresh_from_db()
        self.assertIsNone(job.next_attempt_at)
        self.assertIsNone(job.delivery_claim_token)
        attempt = DeliveryAttempt.objects.get(publication_job=job)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.UNCERTAIN)
        self.assertFalse(attempt.retryable)
        self.invoke(job.pk, error='job_not_processable')
        self.assertEqual(len(self.adapter.invocations), 1)
        self.assertEqual(DeliveryAttempt.objects.count(), 1)

    def test_transient_preserves_backoff_and_due_retry(self):
        _, job = self.schedule_video('retry')
        self.adapter.error = AdapterTransientError('synthetic transient')
        summary = self.invoke(job.pk, error='transient')
        self.assertEqual(summary['outcome'], 'retry_scheduled')
        job.refresh_from_db()
        self.assertEqual(job.next_attempt_at, NOW + timedelta(minutes=5))
        self.invoke(job.pk, error='job_not_processable')
        self.adapter.error = None
        with patch.object(command.timezone, 'now', return_value=job.next_attempt_at):
            self.invoke(job.pk)
        self.assertEqual(len(self.adapter.invocations), 2)
        self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), 2)

    def test_worker_rechecks_claim_after_preflight(self):
        _, job = self.schedule_video('claim-race')
        def concurrent_claim():
            claim_due_publication(job.pk, now=NOW)
            return self.registry(self.adapter)
        self.factory.side_effect = concurrent_claim
        summary = self.invoke(job.pk, error='job_not_claimed')
        self.assertEqual(summary['outcome'], 'skipped')
        self.assertEqual(summary['final_status'], 'publishing')
        self.assertEqual(self.adapter.invocations, [])
        self.assertEqual(DeliveryAttempt.objects.count(), 1)

    def test_sensitive_errors_never_reach_output_or_exception_chain(self):
        secret = ('synthetic-token synthetic-app-secret synthetic-r2-key '
                  'https://r2.example.test/media?X-Amz-Signature=synthetic-signature '
                  '{"raw_graph": "synthetic-graph"} raw-s3-error')
        for index, stage in enumerate(('config', 'unexpected', 'adapter', 'classification', 'worker', 'database')):
            _, job = self.schedule_video(f'secrets-{index}')
            self.factory.side_effect = None
            self.adapter.error = None
            error = RuntimeError(secret)
            target = None
            if stage in ('config', 'unexpected'):
                self.factory.side_effect = AdapterConfigurationError(secret) if stage == 'config' else error
            elif stage in ('adapter', 'classification'):
                self.adapter.error = AdapterPermanentError(secret)
                if stage == 'classification':
                    self.adapter.error.classification = secret
            else:
                target = 'process_publication_job' if stage == 'worker' else None
            stdout, stderr = StringIO(), StringIO()
            guard = nullcontext()
            if target:
                guard = patch.object(command, target, side_effect=error)
            elif stage == 'database':
                guard = patch.object(PublicationJob.objects, 'filter', side_effect=error)
            with guard:
                with self.assertRaises(CommandError) as caught:
                    call_command('deliver_publication_job', str(job.pk), '--confirm-live-delivery',
                                 stdout=stdout, stderr=stderr, traceback=True)
            rendered = stdout.getvalue() + stderr.getvalue() + ''.join(traceback.format_exception(caught.exception))
            for token in secret.split():
                self.assertNotIn(token, rendered)
            self.assertIsNone(caught.exception.__context__)

    def test_graph_diagnostics_persist_but_cli_only_reports_classification(self):
        forbidden = (TOKEN, SECRET, SIGNED_URL, "Authorization", "Bearer",
                     "synthetic-r2-key", "provider-message-sentinel", "raw-body-sentinel")
        for transient in (False, True):
            _, job = self.schedule_video(f'graph-diagnostics-{transient}')
            payload = {"error": {"code": 100, "error_subcode": 33,
                       "is_transient": transient, "type": " ".join(forbidden),
                       "message": " ".join(forbidden)}, "raw": "raw-body-sentinel"}
            factory = HTTPFactory(Response(400, payload))
            client = client_for(factory)
            expected = AdapterTransientError if transient else AdapterPermanentError
            with self.assertRaises(expected) as caught:
                client.publish_container(Container("101"))
            self.assertIsNone(caught.exception.__context__)
            self.assertIsNone(caught.exception.__cause__)
            self.adapter.error = caught.exception
            classification = 'transient' if transient else 'permanent'
            summary = self.invoke(job.pk, error=classification)
            self.assertEqual(summary, {
                'job_id': job.pk, 'outcome': 'retry_scheduled' if transient else 'failed',
                'final_status': 'retry_wait' if transient else 'failed',
                'error_classification': classification,
            })
            job.refresh_from_db()
            attempt = DeliveryAttempt.objects.get(publication_job=job)
            expected_message = (
                f"Instagram{classification.title()}Error: Instagram publishing failed "
                f"(classification={classification}, http_status=400, code=100, subcode=33, "
                f"is_transient={str(transient).lower()}, container_id=101)."
            )
            self.assertEqual(attempt.error_message, expected_message)
            self.assertEqual(job.last_error, f"{classification}: {expected_message}")
            self.assertEqual(attempt.retryable, transient)
            rendered = (attempt.error_message + job.last_error + json.dumps(summary)
                        + ''.join(traceback.format_exception(caught.exception)))
            for value in (*forbidden, json.dumps(payload)):
                self.assertNotIn(value, rendered)
            self.assertEqual(len(factory.requests), 1)
            if not transient:
                self.assertIsNone(job.next_attempt_at)
                self.invoke(job.pk, error='job_not_processable')

    def test_success_does_not_echo_untrusted_external_identity(self):
        _, job = self.schedule_video('unsafe-id')
        self.adapter.result = replace(
            self.adapter.result, external_publication_id='https://r2.example.test/?secret=synthetic',
        )
        summary = self.invoke(job.pk)
        self.assertNotIn('external_post_id', summary)


class FacebookOneShotTests(PublicationWorkerFixtureMixin, TestCase):
    invoke = DeliverPublicationJobTests.invoke
    assert_no_io = DeliverPublicationJobTests.assert_no_io

    def setUp(self):
        super().setUp()
        from content_engine.delivery import runtime
        from tests.safe.test_delivery_runtime import facebook_environment
        self.runtime = runtime
        self.enterContext(patch.dict('os.environ', facebook_environment(), clear=True))
        self.enterContext(patch.object(command.timezone, 'now', return_value=NOW))
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
                       for target in ('socket.create_connection', 'socket.getaddrinfo',
                                      'socket.socket.connect', 'socket.socket.connect_ex',
                                      'socket.socket.sendto', 'dotenv.load_dotenv')]
        self.addCleanup(self.assert_no_io)

    def test_runtime_flags_gate_each_destination_before_claim(self):
        # Real runtime parsing/registration, deterministic adapters, real CP-005.
        for instagram in (False, True):
            for facebook in (False, True):
                for destination in ('instagram', 'facebook'):
                    with self.subTest(instagram=instagram, facebook=facebook, destination=destination):
                        _, job = self.schedule_video(f'{instagram}-{facebook}-{destination}',
                                                     destination=destination)
                        ig = self.raising('instagram', None)
                        fb = self.raising('facebook', None)
                        enabled = instagram if destination == 'instagram' else facebook
                        with patch.dict('os.environ', {
                            'INSTAGRAM_DELIVERY_ENABLED': str(instagram),
                            'FACEBOOK_DELIVERY_ENABLED': str(facebook),
                        }), patch.object(self.runtime, '_build_instagram', return_value=ig), \
                                patch.object(self.runtime, '_build_facebook', return_value=fb), \
                                patch.object(command, 'process_publication_job',
                                             wraps=command.process_publication_job) as worker:
                            self.invoke(job.pk, error=None if enabled else 'delivery_disabled')
                        job.refresh_from_db()
                        self.assertEqual(job.status, 'published' if enabled else 'scheduled')
                        self.assertEqual(job.attempt_count, int(enabled))
                        self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), int(enabled))
                        self.assertEqual(len(ig.invocations), int(enabled and destination == 'instagram'))
                        self.assertEqual(len(fb.invocations), int(enabled and destination == 'facebook'))
                        if enabled:
                            worker.assert_called_once()
                            self.assertEqual(worker.call_args.args[0], job.pk)
                            self.assertIs(worker.call_args.args[1].get(destination),
                                          ig if destination == 'instagram' else fb)
                        else:
                            worker.assert_not_called()

    def test_command_accepts_runtime_opt_in_variants_for_both_providers(self):
        for destination in ('instagram', 'facebook'):
            for flag in ('true', '1', 'yes', 'on', ' TRUE '):
                _, job = self.schedule_video(f'{destination}-{flag}', destination=destination)
                adapter = self.raising(destination, None)
                with patch.dict('os.environ', {f'{destination.upper()}_DELIVERY_ENABLED': flag}, clear=True), \
                        patch.object(self.runtime, f'_build_{destination}', return_value=adapter):
                    self.invoke(job.pk)
                self.assertEqual(len(adapter.invocations), 1)

    def facebook_job_and_adapter(self, suffix, failure=None):
        import hashlib
        from io import BytesIO
        from unittest.mock import Mock
        from PIL import Image
        from content_engine.delivery.facebook.adapter import FacebookPlatformAdapter
        from content_engine.delivery.facebook.client import FacebookClient, RecordingFacebookTransport
        from content_engine.models import ContentItem
        from content_engine.services.publications import create_publication_job, schedule_publication_job
        from tests.safe.test_facebook_adapter import TrackingStaging
        from tests.safe.test_facebook_foundation import config
        output = BytesIO()
        Image.new('RGB', (12, 8), 'blue').save(output, format='PNG')
        master = output.getvalue()
        item = self.create_content(ContentItem.ContentType.PREDICTION_OF_DAY, suffix)
        graphic = self.create_graphic(item, suffix, sha256=hashlib.sha256(master).hexdigest())
        job = create_publication_job(content_item=item, artifact=graphic,
                                     destination='facebook', placement='feed')
        job = schedule_publication_job(self.approve(job), scheduled_for=NOW)
        transport = RecordingFacebookTransport(failure=failure)
        client = Mock(wraps=FacebookClient(config(), transport=transport))
        adapter = FacebookPlatformAdapter(
            client=client, staging=TrackingStaging(), reader=Mock(return_value=master),
            clock=lambda: NOW, monotonic=lambda: 0, staging_ttl=timedelta(seconds=1800),
            delivery_timeout_seconds=600,
        )
        return job, adapter, transport

    def test_facebook_success_permanent_uncertain_and_retry_through_worker(self):
        from content_engine.delivery.facebook.errors import FacebookFailure, Operation
        from tests.safe.test_facebook_foundation import TOKEN as FB_TOKEN, IMAGE, SECRET as FB_SECRET
        cases = (
            (None, None, 'published', DeliveryAttempt.Status.SUCCEEDED),
            (FacebookFailure(http_status=400, code=100), 'permanent', 'failed', DeliveryAttempt.Status.PERMANENT_FAILURE),
            (FacebookFailure(ambiguous_publish=True), 'uncertain_delivery', 'failed', DeliveryAttempt.Status.UNCERTAIN),
            (FacebookFailure(http_status=429, code=4), 'transient', 'retry_wait', DeliveryAttempt.Status.RETRYABLE_FAILURE),
        )
        for index, (failure, classification, status, attempt_status) in enumerate(cases):
            job, adapter, transport = self.facebook_job_and_adapter(f'fb-outcome-{index}', failure)
            with patch.object(self.runtime, '_build_facebook', return_value=adapter), \
                    patch.object(command, 'process_publication_job', wraps=command.process_publication_job) as worker:
                summary = self.invoke(job.pk, error=classification)
                worker.assert_called_once()
                self.assertEqual(worker.call_args.args[0], job.pk)
                self.assertIs(worker.call_args.args[1].get('facebook'), adapter)
                job.refresh_from_db()
                attempt = DeliveryAttempt.objects.get(publication_job=job)
                self.assertEqual(job.status, status)
                self.assertEqual(summary['final_status'], status)
                self.assertEqual(attempt.status, attempt_status)
                self.assertIsNone(job.delivery_claim_token)
                if classification is None:
                    self.assertEqual(summary, dict(job_id=job.pk, outcome='published',
                                                   final_status='published', external_post_id=job.external_post_id))
                    self.assertTrue(job.external_post_id.isdecimal())
                else:
                    self.assertEqual(summary, dict(job_id=job.pk,
                        outcome='retry_scheduled' if classification == 'transient' else 'failed',
                        final_status=status, error_classification=classification))
                rendered = json.dumps(summary) + attempt.error_message + job.last_error
                for secret in (FB_TOKEN, IMAGE, FB_SECRET, 'Authorization', 'Bearer'):
                    self.assertNotIn(secret, rendered)
                self.invoke(job.pk, error='job_not_processable')
                self.assertEqual(transport.operations, (Operation.PUBLISH_IMAGE,))
                self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), 1)
                if classification == 'transient':
                    self.assertTrue(attempt.retryable)
                    self.assertEqual(job.next_attempt_at, NOW + timedelta(minutes=5))
                    transport._failure = None
                    with patch.object(command.timezone, 'now', return_value=job.next_attempt_at):
                        self.invoke(job.pk)
                    job.refresh_from_db()
                    self.assertEqual(job.status, 'published')
                    self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), 2)
                else:
                    self.assertIsNone(job.next_attempt_at)
                    self.assertFalse(attempt.retryable)

    def test_facebook_graph_body_and_message_never_reach_operator_or_storage(self):
        from content_engine.delivery.facebook.errors import FacebookFailure, Operation
        from tests.safe.test_facebook_foundation import TOKEN as FB_TOKEN, IMAGE, SECRET as FB_SECRET
        forbidden = (FB_TOKEN, IMAGE, FB_SECRET, 'raw-graph-body', 'graph-message-sentinel', 'Authorization')
        payload = {'error': {'code': 100, 'message': ' '.join(forbidden), 'type': FB_SECRET},
                   'raw': 'raw-graph-body'}
        failure = FacebookFailure.from_graph(payload, operation=Operation.PUBLISH_IMAGE, http_status=400)
        job, adapter, _ = self.facebook_job_and_adapter('fb-graph-redaction', failure)
        with patch.object(self.runtime, '_build_facebook', return_value=adapter):
            summary = self.invoke(job.pk, error='permanent')
        job.refresh_from_db()
        attempt = DeliveryAttempt.objects.get(publication_job=job)
        rendered = json.dumps(summary) + attempt.error_message + job.last_error
        for value in forbidden:
            self.assertNotIn(value, rendered)

    def test_runtime_configuration_failure_is_safe_and_precedes_claim(self):
        _, job = self.schedule_video('fb-invalid-config', destination='facebook')
        with patch.dict('os.environ', {
            'FACEBOOK_DELIVERY_ENABLED': 'true',
            'FACEBOOK_PAGE_ACCESS_TOKEN': 'synthetic-secret-token',
            'FACEBOOK_PAGE_ID': 'synthetic-secret-invalid',
            'FACEBOOK_API_VERSION': 'v99.0',
        }, clear=True), patch.object(command, 'process_publication_job') as worker:
            summary = self.invoke(job.pk, error='configuration')
        self.assertEqual(summary['outcome'], 'rejected')
        self.assertNotIn('synthetic-secret', json.dumps(summary))
        worker.assert_not_called()
        self.assertFalse(DeliveryAttempt.objects.exists())
        job.refresh_from_db()
        self.assertEqual(job.attempt_count, 0)


class YouTubeOneShotTests(PublicationWorkerFixtureMixin, TestCase):
    invoke = DeliverPublicationJobTests.invoke
    assert_no_io = DeliverPublicationJobTests.assert_no_io

    def setUp(self):
        super().setUp()
        from content_engine.delivery import runtime
        from tests.safe.test_delivery_runtime import youtube_environment
        self.runtime = runtime
        self.enterContext(patch.dict('os.environ', youtube_environment(), clear=True))
        self.enterContext(patch.object(command.timezone, 'now', return_value=NOW))
        self.guards = [self.enterContext(patch(target, side_effect=AssertionError('Forbidden IO')))
                       for target in ('socket.create_connection', 'socket.getaddrinfo',
                                      'socket.socket.connect', 'socket.socket.connect_ex',
                                      'socket.socket.sendto', 'dotenv.load_dotenv')]
        self.addCleanup(self.assert_no_io)

    def job(self, suffix):
        return self.schedule_video(suffix, destination='youtube', placement='short')[1]

    def test_all_flags_select_youtube_or_block_before_claim(self):
        from itertools import product
        for ig, fb, yt in product((False, True), repeat=3):
            job = self.job(f'yt-flags-{ig}-{fb}-{yt}')
            adapters = {name: self.raising(name, None) for name in ('instagram', 'facebook', 'youtube')}
            with self.subTest(ig=ig, fb=fb, yt=yt), patch.dict('os.environ', {
                'INSTAGRAM_DELIVERY_ENABLED': str(ig), 'FACEBOOK_DELIVERY_ENABLED': str(fb),
                'YOUTUBE_DELIVERY_ENABLED': str(yt),
            }), patch.object(self.runtime, '_build_instagram', return_value=adapters['instagram']), \
                    patch.object(self.runtime, '_build_facebook', return_value=adapters['facebook']), \
                    patch.object(self.runtime, '_build_youtube', return_value=adapters['youtube']), \
                    patch.object(command, 'process_publication_job', wraps=command.process_publication_job) as worker:
                self.invoke(job.pk, error=None if yt else 'delivery_disabled')
            job.refresh_from_db()
            self.assertEqual(job.status, 'published' if yt else 'scheduled')
            self.assertEqual(job.attempt_count, int(yt))
            self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), int(yt))
            self.assertEqual(len(adapters['youtube'].invocations), int(yt))
            self.assertEqual(adapters['instagram'].invocations, [])
            self.assertEqual(adapters['facebook'].invocations, [])
            if yt:
                worker.assert_called_once()
                self.assertIs(worker.call_args.args[1].get('youtube'), adapters['youtube'])
            else:
                worker.assert_not_called()

    def test_confirmation_and_configuration_precede_claim(self):
        job = self.job('yt-confirm')
        with patch.object(command, 'process_publication_job') as worker:
            self.invoke(job.pk, confirm=False, error='confirmation_required')
            for values in ({'YOUTUBE_DELIVERY_ENABLED': 'true'},
                           {'YOUTUBE_DELIVERY_ENABLED': 'synthetic-secret-invalid'}):
                with patch.dict('os.environ', values, clear=True):
                    self.invoke(job.pk, error='configuration')
            worker.assert_not_called()
        self.assertFalse(DeliveryAttempt.objects.exists())
        job.refresh_from_db()
        self.assertEqual(job.attempt_count, 0)

    def test_real_runtime_adapter_client_worker_with_fake_transport(self):
        import hashlib
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from django.test import override_settings
        from content_engine.delivery.youtube.client import RecordingYouTubeTransport, YouTubeVideo
        from content_engine.delivery.youtube.oauth import GoogleOAuthTokenResponse
        from content_engine.delivery.youtube.errors import Phase, YouTubeFailure
        from content_engine.models import ContentItem
        from content_engine.services.publications import create_publication_job, schedule_publication_job
        from tests.safe.test_youtube_foundation import RAW, TOKEN, SECRET, REFRESH, URL
        forbidden = (TOKEN, SECRET, REFRESH, URL, 'Authorization', repr(RAW), 'raw-Google-body')
        cases = ((None, None, 'published', DeliveryAttempt.Status.SUCCEEDED),
                 (YouTubeFailure(Phase.UPLOAD, http_status=429), 'transient',
                  'retry_wait', DeliveryAttempt.Status.RETRYABLE_FAILURE),
                 (RuntimeError(' '.join(forbidden)), 'uncertain_delivery',
                  'failed', DeliveryAttempt.Status.UNCERTAIN))
        for index, (failure, classification, status, attempt_status) in enumerate(cases):
            suffix = f'yt-real-{index}'
            item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, suffix)
            render = self.create_video(item, suffix)
            render.artifact_sha256 = hashlib.sha256(RAW).hexdigest()
            render.save(update_fields=['artifact_sha256'])
            job = create_publication_job(content_item=item, artifact=render,
                                         destination='youtube', placement='short', visibility='private')
            job = schedule_publication_job(self.approve(job), scheduled_for=NOW)
            transport = Mock(wraps=RecordingYouTubeTransport())
            transport.upload.side_effect = failure if isinstance(failure, Exception) else None
            transport.upload.return_value = failure if isinstance(failure, YouTubeFailure) else YouTubeVideo('AbCdEf123_-')
            with TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory)), \
                    patch('content_engine.delivery.youtube.http.YouTubeHTTPTransport', return_value=transport), \
                    patch('content_engine.delivery.youtube.oauth.GoogleOAuthHTTPTransport.refresh',
                          return_value=GoogleOAuthTokenResponse('synthetic-access-token', 3600)) as refresh, \
                    patch.object(command, 'process_publication_job', wraps=command.process_publication_job) as worker:
                path = Path(directory) / render.artifact_path
                path.parent.mkdir(parents=True)
                path.write_bytes(RAW)
                summary = self.invoke(job.pk, error=classification)
                worker.assert_called_once()
                self.assertIsInstance(worker.call_args.args[1].get('youtube'), self.runtime.YouTubePlatformAdapter)
                refresh.assert_called_once()
                transport.start_session.assert_called_once()
                transport.upload.assert_called_once()
                request = transport.upload.call_args.args[1]
                self.assertEqual(request.video_bytes, RAW)
                self.assertEqual(request.title, job.title_text)
                self.assertEqual(request.description, job.caption_text)
                self.assertEqual(request.privacy_status, 'private')
                job.refresh_from_db()
                attempt = DeliveryAttempt.objects.get(publication_job=job)
                self.assertEqual(job.status, status)
                self.assertEqual(attempt.status, attempt_status)
                self.assertIsNone(job.delivery_claim_token)
                if classification is None:
                    self.assertEqual(job.external_post_id, 'AbCdEf123_-')
                    self.assertEqual(summary, dict(job_id=job.pk, outcome='published',
                                                  final_status='published', external_post_id='AbCdEf123_-'))
                    self.assertEqual(attempt.provider_status, 'uploaded')
                for value in forbidden:
                    self.assertNotIn(value, json.dumps(summary) + attempt.error_message + job.last_error)
                self.invoke(job.pk, error='job_not_processable')
                transport.upload.assert_called_once()
                if classification == 'transient':
                    self.assertTrue(attempt.retryable)
                    self.assertEqual(job.next_attempt_at, NOW + timedelta(minutes=5))
                    transport.upload.return_value = YouTubeVideo('AbCdEf123_-')
                    with patch.object(command.timezone, 'now', return_value=job.next_attempt_at):
                        self.invoke(job.pk)
                    job.refresh_from_db()
                    self.assertEqual(job.status, 'published')
                    self.assertEqual(DeliveryAttempt.objects.filter(publication_job=job).count(), 2)
                else:
                    self.assertIsNone(job.next_attempt_at)
                    self.assertFalse(attempt.retryable)

    def test_external_identity_allowlist_is_destination_specific(self):
        cases = [('youtube', value, valid) for value, valid in (
            ('AbCdEf123_-', True), ('12345678901', True), ('123', False),
            ('a' * 10, False), ('a' * 12, False), ('abcdefghij!', False),
            ('AbCdEf123_-\n', False), ('https://secret.test', False), ('я' * 11, False))]
        cases += [(destination, value, valid) for destination in ('instagram', 'facebook')
                  for value, valid in (('123', True), ('9' * 255, True), ('9' * 256, False),
                                       ('AbCdEf123_-', False))]
        cases += [('tiktok', '12345678901', False)]
        for index, (destination, value, valid) in enumerate(cases):
            placement = {'youtube': 'short', 'tiktok': 'video'}.get(destination, 'reel')
            _, job = self.schedule_video(f'id-{index}', destination=destination, placement=placement)
            adapter = self.raising(destination, None)
            adapter.result = AdapterDeliveryResult(destination=destination, success=True,
                                                   external_publication_id=value)
            with patch.object(command, 'build_publication_delivery_registry', return_value=self.registry(adapter)):
                summary = self.invoke(job.pk, error='configuration' if len(value) > 255 else None)
            self.assertEqual('external_post_id' in summary, valid)
            if valid:
                self.assertEqual(summary['external_post_id'], value)

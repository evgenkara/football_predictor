"""YT-001B offline adapter acceptance and resolved metadata regressions."""
import hashlib
import inspect
import traceback
from dataclasses import fields, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from content_engine.delivery import worker
from content_engine.delivery.artifacts import LocalArtifactReader
from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterPermanentError,
    AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.staging import PinnedMedia
from content_engine.delivery.youtube.adapter import YouTubePlatformAdapter
from content_engine.delivery.youtube.client import (
    RecordingYouTubeTransport, YouTubeClient, YouTubeRequest, YouTubeVideo,
)
from content_engine.delivery.youtube.config import YouTubeConfig
from content_engine.delivery.youtube.errors import Phase, YouTubeFailure, map_failure
from content_engine.delivery.youtube.tokens import RecordingTokenProvider
from content_engine.models import DeliveryAttempt, PublicationJob
from content_engine.services.publications import PublicationPackage, build_publication_package
from tests.safe.test_youtube_foundation import RAW, TOKEN, SECRET, REFRESH, URL


class YouTubeAdapterMetadataRegressionTests(SimpleTestCase):
    def test_package_builder_carries_governed_title_and_visibility(self):
        caption = "Exact approved headline\n\nExact description. #Magicscore"
        job = PublicationJob(
            pk=17, destination=PublicationJob.Destination.YOUTUBE,
            placement=PublicationJob.Placement.SHORT,
            media_kind=PublicationJob.MediaKind.VIDEO,
            status=PublicationJob.Status.APPROVED,
            title_text="Governed title", visibility="unlisted",
            caption_text=caption, publication_key="synthetic-publication-key",
        )
        path = "artifacts/content/renders/synthetic/video.mp4"
        # Isolate persistence and pin validation; exercise the real package mapper.
        with patch.object(PublicationJob.objects, "get", return_value=job), patch(
            "content_engine.services.publications._assert_artifact_unchanged",
            return_value=(None, {}, (path,), None),
        ):
            package = build_publication_package(job)
        self.assertEqual(package.destination, PublicationJob.Destination.YOUTUBE)
        self.assertEqual(package.caption, caption)
        self.assertEqual(package.artifact_paths, (path,))
        names = {field.name for field in fields(PublicationPackage)}
        self.assertTrue({"title", "visibility"} <= names)
        self.assertTrue({"description", "privacy_status", "metadata"}.isdisjoint(names))
        self.assertEqual(package.title, "Governed title")
        self.assertEqual(package.visibility, "unlisted")

    def test_existing_config_has_no_governed_publication_metadata(self):
        self.assertEqual(
            {field.name for field in fields(YouTubeConfig)},
            {"client_id", "client_secret", "refresh_token"},
        )

    def test_missing_privacy_cannot_construct_upload_request(self):
        with self.assertRaises(TypeError):
            YouTubeRequest(title="Synthetic title", description="Exact caption", video_bytes=b"MP4")
        for privacy in (None, "", "PRIVATE"):
            with self.subTest(privacy=privacy), self.assertRaises(AdapterPermanentError):
                YouTubeRequest(title="Synthetic title", description="Exact caption",
                               privacy_status=privacy, video_bytes=b"MP4")

    def test_valid_publication_caption_cannot_generally_be_used_as_title(self):
        # Captions permit newlines and lengths beyond YouTube's title limit.
        # Splitting/truncating would invent semantics absent from the package.
        for caption in ("Headline\n\nCall to action", "x" * 101):
            with self.subTest(caption=caption), self.assertRaises(AdapterPermanentError):
                YouTubeRequest(title=caption, description=caption,
                               privacy_status="private", video_bytes=b"MP4")


class YouTubeAdapterTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = 'artifacts/content/renders/exact/video.mp4'
        self.file = self.root / self.path
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(RAW)
        self.pin = PinnedMedia('a' * 64, self.path, hashlib.sha256(RAW).hexdigest(), 'video/mp4')
        self.package = PublicationPackage(1, 2, 'youtube', 'short', 'video', (self.path,),
                                          None, ' Exact caption\n#Tag ', None, 'key',
                                          ' Governed title ', 'private')
        self.transport = Mock(wraps=RecordingYouTubeTransport())
        self.client = Mock(wraps=YouTubeClient(transport=self.transport,
                                             token_provider=RecordingTokenProvider()))
        self.reader = Mock(wraps=LocalArtifactReader(self.root))
        self.resolver = Mock(return_value=(self.pin,))
        self.clock = Mock(return_value=0)
        self.adapter = YouTubePlatformAdapter(client=self.client, reader=self.reader,
            resolver=self.resolver, monotonic=self.clock, delivery_timeout_seconds=10)

    def test_capabilities_and_success_exact_bytes_metadata(self):
        caps = self.adapter.capabilities()
        self.assertEqual(caps.destination, PublicationJob.Destination.YOUTUBE)
        self.assertEqual(caps.supported_placements, {'short'})
        self.assertEqual(caps.supported_media_kinds, {'video'})
        result = self.adapter.publish(self.package)
        request = self.client.start_upload.call_args.args[0]
        self.assertEqual(request.title, self.package.title)
        self.assertEqual(request.description, self.package.caption)
        self.assertEqual(request.privacy_status, self.package.visibility)
        self.assertEqual(request.mime_type, 'video/mp4')
        self.assertEqual(request.video_bytes, RAW)
        self.assertIs(self.transport.upload.call_args.args[1].video_bytes, request.video_bytes)
        self.assertEqual(self.file.read_bytes(), RAW)
        self.assertEqual(list(self.root.rglob('*.*')), [self.file])
        self.assertEqual(result.external_publication_id, request.fingerprint()[:11])
        self.assertEqual(result.provider_status, 'uploaded')
        self.assertEqual(result.destination, 'youtube')
        self.assertTrue(result.success)
        self.assertIsNone(result.external_url)
        self.assertEqual([c[0] for c in self.client.mock_calls], ['start_upload', 'finish_upload'])
        self.assertEqual(self.clock.call_count, 5)

    def test_rejects_all_other_capabilities(self):
        for field, values in [('destination', ['facebook', 'instagram', 'tiktok']),
                              ('placement', ['feed', 'reel', 'video']),
                              ('media_kind', ['single_image', 'carousel'])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(AdapterCapabilityError):
                    self.adapter.publish(replace(self.package, **{field: value}))
        self.resolver.assert_not_called()
        self.client.start_upload.assert_not_called()

    def test_requires_authoritative_package(self):
        with self.assertRaises(AdapterCapabilityError):
            self.adapter.publish(object())

    def test_exactly_one_artifact_and_path(self):
        for paths in [(), (self.path, self.path), ('artifacts/content/other.mp4',)]:
            with self.subTest(paths=paths), self.assertRaises(AdapterCapabilityError):
                self.adapter.publish(replace(self.package, artifact_paths=paths))
        for pins in [(), (self.pin, self.pin), (object(),)]:
            self.resolver.return_value = pins
            with self.subTest(pins=len(pins)), self.assertRaises(AdapterCapabilityError):
                self.adapter.publish(self.package)
        self.reader.assert_not_called()
        self.client.start_upload.assert_not_called()

    def test_missing_artifact_has_no_discovery_fallback(self):
        self.file.rename(self.file.with_name('fallback.mp4'))
        with self.assertRaises(AdapterPermanentError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_not_called()

    def test_sha_mismatch(self):
        self.file.write_bytes(b'changed')
        with self.assertRaises(AdapterPermanentError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_not_called()

    def test_adapter_reverifies_injected_reader(self):
        self.reader.side_effect = lambda pin: b'changed'
        with self.assertRaises(AdapterPermanentError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_not_called()

    def test_only_mp4(self):
        for mime in ['image/jpeg', 'image/png']:
            self.resolver.return_value = (replace(self.pin, media_type=mime),)
            with self.subTest(mime=mime), self.assertRaises(AdapterCapabilityError):
                self.adapter.publish(self.package)
        self.reader.assert_not_called()

    def test_metadata_validation_is_configuration_without_fallback(self):
        for field, values in [('title', [None, '', ' ', 'x' * 101, 'line\nbreak']),
                              ('visibility', [None, '', 'PRIVATE', 'friends']),
                              ('caption', [None, '<invalid>'])]:
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(AdapterConfigurationError):
                    self.adapter.publish(replace(self.package, **{field: value}))
        self.client.start_upload.assert_not_called()

    def test_all_explicit_visibilities(self):
        for visibility in ['private', 'unlisted', 'public']:
            with self.subTest(visibility=visibility):
                self.adapter.publish(replace(self.package, visibility=visibility))
                self.assertEqual(self.client.start_upload.call_args.args[0].privacy_status, visibility)

    def test_budget_strictly_inside_lease(self):
        for budget in [True, None, '10', 0, -1, float('nan'), float('inf'),
                       worker.DELIVERY_LEASE_DURATION.total_seconds()]:
            with self.subTest(budget=budget), self.assertRaises(AdapterConfigurationError):
                YouTubePlatformAdapter(client=self.client, reader=self.reader,
                                       delivery_timeout_seconds=budget)

    def test_deadline_before_artifacts(self):
        self.clock.side_effect = [0, 10]
        with self.assertRaises(AdapterTransientError):
            self.adapter.publish(self.package)
        self.resolver.assert_not_called()
        self.client.start_upload.assert_not_called()

    def test_deadline_before_session(self):
        self.clock.side_effect = [0, 0, 10]
        with self.assertRaises(AdapterTransientError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_not_called()

    def test_deadline_after_session_and_immediately_before_finish(self):
        for times in [[0, 0, 0, 10], [0, 0, 0, 0, 10]]:
            self.client.reset_mock()
            self.transport.reset_mock()
            self.clock.side_effect = times
            with self.subTest(times=times), self.assertRaises(AdapterTransientError) as caught:
                self.adapter.publish(self.package)
            self.assertNotIsInstance(caught.exception, AdapterUncertainError)
            self.client.start_upload.assert_called_once()
            self.client.finish_upload.assert_not_called()
            self.transport.start_session.assert_called_once()
            self.transport.upload.assert_not_called()

    def test_control_returns_between_client_phases(self):
        events = []
        self.clock.side_effect = lambda: events.append('check') or 0
        self.client.start_upload.side_effect = lambda req: events.append('start') or object()
        self.client.finish_upload.side_effect = lambda prepared: events.append('finish') or YouTubeVideo('Abc_123-xy0')
        self.adapter.publish(self.package)
        self.assertEqual(events, ['check', 'check', 'check', 'start', 'check', 'check', 'finish'])

    def test_typed_taxonomy_preserved_without_retry(self):
        cases = [(Phase.SESSION, 401, False, AdapterConfigurationError),
                 (Phase.SESSION, 400, False, AdapterPermanentError),
                 (Phase.SESSION, 503, False, AdapterTransientError),
                 (Phase.UPLOAD, 403, False, AdapterConfigurationError),
                 (Phase.UPLOAD, 400, False, AdapterPermanentError),
                 (Phase.UPLOAD, 429, False, AdapterTransientError),
                 (Phase.UPLOAD, 503, True, AdapterUncertainError)]
        for phase, status, ambiguous, kind in cases:
            self.client.reset_mock(side_effect=True)
            failure = YouTubeFailure(phase, http_status=status, ambiguous=ambiguous)
            method = self.client.start_upload if phase == Phase.SESSION else self.client.finish_upload
            method.side_effect = map_failure(failure)
            with self.subTest(phase=phase, status=status), self.assertRaises(kind) as caught:
                self.adapter.publish(self.package)
            self.assertEqual(caught.exception.failure, failure)
            self.assertIsNone(caught.exception.__context__)
            self.client.start_upload.assert_called_once()
            self.assertEqual(self.client.finish_upload.call_count, int(phase == Phase.UPLOAD))

    def test_unknown_errors_sanitized_by_submission_boundary(self):
        secrets = [TOKEN, REFRESH, SECRET, URL, 'raw Google JSON body', 'Authorization: Bearer', repr(RAW)]
        for phase in ['start_upload', 'finish_upload']:
            for error_type in [RuntimeError, AdapterPermanentError, OSError]:
                self.client.reset_mock(side_effect=True)
                getattr(self.client, phase).side_effect = error_type(' '.join(secrets))
                kind = (AdapterUncertainError if phase == 'finish_upload' else
                        AdapterTransientError if error_type is OSError else
                        AdapterPermanentError if error_type is AdapterPermanentError else AdapterConfigurationError)
                with self.subTest(phase=phase, error=error_type), self.assertRaises(kind) as caught:
                    self.adapter.publish(self.package)
                error = caught.exception
                diagnostic = str(error) + repr(error) + ''.join(traceback.format_exception(error)) + worker._safe_error_message(error)
                for secret in secrets:
                    self.assertNotIn(secret, diagnostic)
                self.assertIsNone(error.__context__)
                self.assertIsNone(error.__cause__)
                self.client.start_upload.assert_called_once()
                self.assertEqual(self.client.finish_upload.call_count, int(phase == 'finish_upload'))

    def test_unknown_after_session_before_finish_is_not_uncertain(self):
        self.clock.side_effect = [0, 0, 0, RuntimeError(URL)]
        with self.assertRaises(AdapterConfigurationError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_called_once()
        self.client.finish_upload.assert_not_called()

    def test_invalid_success_is_uncertain(self):
        self.client.finish_upload.return_value = None
        with self.assertRaises(AdapterUncertainError):
            self.adapter.publish(self.package)
        self.client.start_upload.assert_called_once()
        self.client.finish_upload.assert_called_once()

    def test_construction_no_io_or_credentials(self):
        with patch('os.getenv', side_effect=AssertionError('Environment forbidden')):
            adapter = YouTubePlatformAdapter(client=self.client, reader=self.reader,
                                             delivery_timeout_seconds=10)
        self.client.assert_not_called()
        self.assertEqual(self.client.mock_calls, [])
        self.reader.assert_not_called()
        self.resolver.assert_not_called()
        self.assertNotIn(TOKEN, repr(adapter))

    def test_no_staging_transcoding_or_oauth_dependencies(self):
        from content_engine.delivery.youtube import adapter
        source = inspect.getsource(adapter)
        for forbidden in ['R2MediaStaging', 'MediaStaging', 'create_jpeg_derivative',
                          'ffmpeg', 'subprocess', 'upload_video(', 'getenv',
                          'from_environment', 'Authorization', 'get_token']:
            self.assertNotIn(forbidden, source)

    def test_cp005_finalizers_accept_success_retry_and_terminal_uncertainty_without_db(self):
        # Execute real finalizer bodies with only transaction/persistence seams replaced.
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        claim = SimpleNamespace(destination='youtube', publication_job_id=1, delivery_attempt_id=2)
        success = self.adapter.publish(self.package)
        worker._validate_success_result(claim, success)
        job, attempt = Mock(), Mock(attempt_number=1)
        with patch.object(worker, '_locked_owned_claim', return_value=(job, attempt)):
            result = worker.finalize_publication_success.__wrapped__(claim, success, now=now)
        self.assertEqual(result.outcome, 'published')
        self.assertEqual(attempt.status, DeliveryAttempt.Status.SUCCEEDED)
        self.assertEqual(attempt.provider_status, 'uploaded')
        self.assertEqual(job.external_post_id, success.external_publication_id)
        for method, error, outcome, status in [
            ('start_upload', map_failure(YouTubeFailure(Phase.SESSION, network=True)),
             'retry_scheduled', DeliveryAttempt.Status.RETRYABLE_FAILURE),
            ('finish_upload', RuntimeError(URL), 'failed', DeliveryAttempt.Status.UNCERTAIN),
        ]:
            self.client.reset_mock(side_effect=True)
            getattr(self.client, method).side_effect = error
            with self.assertRaises((AdapterTransientError, AdapterUncertainError)) as caught:
                self.adapter.publish(self.package)
            job, attempt = Mock(), Mock(attempt_number=1)
            with patch.object(worker, '_locked_owned_claim', return_value=(job, attempt)):
                result = worker.finalize_publication_failure.__wrapped__(claim, caught.exception, now=now)
            self.assertEqual(result.outcome, outcome)
            self.assertEqual(attempt.status, status)
            self.assertEqual(attempt.retryable, method == 'start_upload')
            if method == 'finish_upload':
                self.assertIsNone(job.next_attempt_at)
                self.assertEqual(attempt.error_classification, 'uncertain_delivery')

"""Two-phase upload capability security and failure semantics; mocked transport only."""
from copy import copy
from dataclasses import replace
from unittest.mock import Mock

from django.test import SimpleTestCase
from content_engine.delivery.errors import AdapterPermanentError, AdapterTransientError, AdapterUncertainError
from content_engine.delivery.youtube import (
    YouTubeClient, YouTubePreparedUpload, RecordingYouTubeTransport, RecordingTokenProvider,
)
from content_engine.delivery.youtube.errors import Phase, YouTubeFailure
from tests.safe.test_youtube_foundation import request, RAW


class YouTubeBoundaryTests(SimpleTestCase):
    def setUp(self):
        self.transport = Mock(wraps=RecordingYouTubeTransport())
        self.tokens = Mock(wraps=RecordingTokenProvider())
        self.client = YouTubeClient(transport=self.transport, token_provider=self.tokens)

    def test_start_returns_control_without_submitting_bytes(self):
        prepared = self.client.start_upload(request())
        self.assertIsInstance(prepared, YouTubePreparedUpload)
        self.tokens.get_token.assert_called_once_with()
        self.transport.start_session.assert_called_once()
        self.transport.upload.assert_not_called()
        self.client.finish_upload(prepared)
        self.transport.upload.assert_called_once()
        self.assertEqual(self.transport.upload.call_args.args[1].video_bytes, RAW)

    def test_request_fingerprint_and_exact_bytes_are_snapshotted(self):
        original = request()
        fingerprint = original.fingerprint()
        prepared = self.client.start_upload(original)
        # Even bypassing frozen dataclass on the caller's object cannot change the snapshot.
        object.__setattr__(original, "title", "Changed")
        object.__setattr__(original, "video_bytes", b"OTHER")
        self.client.finish_upload(prepared)
        session, pinned, _ = self.transport.upload.call_args.args
        self.assertEqual(session.fingerprint, fingerprint)
        self.assertEqual(pinned.fingerprint(), fingerprint)
        self.assertIs(pinned.video_bytes, RAW)
        self.assertEqual(pinned.title, "Title")

    def test_wrong_handle_forgery_copy_and_other_owner_rejected(self):
        prepared = self.client.start_upload(request())
        other = YouTubeClient(transport=self.transport, token_provider=self.tokens)
        with self.assertRaises(AdapterPermanentError):
            other.finish_upload(prepared)
        with self.assertRaises(AdapterPermanentError):
            copy(self.client).finish_upload(prepared)
        for wrong in (None, request(), object(), YouTubePreparedUpload(), copy(prepared)):
            with self.subTest(kind=type(wrong)), self.assertRaises(AdapterPermanentError):
                self.client.finish_upload(wrong)
        with self.assertRaises(TypeError):
            self.client.finish_upload(prepared, request(title="Other"))
        self.transport.upload.assert_not_called()
        self.client.finish_upload(prepared)

    def test_handle_single_use(self):
        prepared = self.client.start_upload(request())
        self.client.finish_upload(prepared)
        with self.assertRaises(AdapterPermanentError):
            self.client.finish_upload(prepared)
        self.transport.upload.assert_called_once()
        self.transport.start_session.assert_called_once()

    def test_handle_redacted_and_has_no_payload_attributes(self):
        prepared = self.client.start_upload(request())
        self.assertEqual(repr(prepared), "YouTubePreparedUpload(<redacted>)")
        self.assertEqual(str(prepared), repr(prepared))
        for name in ("token", "access_token", "refresh_token", "url", "session", "video_bytes",
                     "request", "client_secret", "__dict__"):
            self.assertFalse(hasattr(prepared, name), name)
        with self.assertRaises(AttributeError):
            prepared.request = request()

    def test_session_fingerprint_mismatch_rejected_before_upload(self):
        session = RecordingYouTubeTransport().start_session(request(), self.tokens.get_token())
        self.transport.start_session.return_value = replace(session, fingerprint="wrong")
        with self.assertRaises(AdapterPermanentError):
            self.client.start_upload(request())
        self.transport.upload.assert_not_called()

    def test_session_transient_never_uncertain_no_retry(self):
        for result in (YouTubeFailure(Phase.SESSION, network=True),
                       YouTubeFailure(Phase.SESSION, http_status=503)):
            self.transport.start_session.return_value = result
            with self.assertRaises(AdapterTransientError):
                self.client.start_upload(request())
        self.assertEqual(self.transport.start_session.call_count, 2)
        self.transport.upload.assert_not_called()

    def test_abandonment_releases_private_payload_without_upload(self):
        import gc
        import weakref
        prepared = self.client.start_upload(request())
        reference = weakref.ref(prepared)
        del prepared
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(len(self.client._prepared), 0)
        self.transport.upload.assert_not_called()

    def test_ambiguous_and_unknown_upload_failures_uncertain_and_consumed(self):
        for outcome in (YouTubeFailure(Phase.UPLOAD, ambiguous=True), RuntimeError("sensitive")):
            with self.subTest(outcome=type(outcome)):
                prepared = self.client.start_upload(request())
                if isinstance(outcome, Exception):
                    self.transport.upload.side_effect = outcome
                else:
                    self.transport.upload.return_value = outcome
                with self.assertRaises(AdapterUncertainError) as caught:
                    self.client.finish_upload(prepared)
                self.assertIsNone(caught.exception.__context__)
                with self.assertRaises(AdapterPermanentError):
                    self.client.finish_upload(prepared)
        self.assertEqual(self.transport.upload.call_count, 2)
        self.assertEqual(self.transport.start_session.call_count, 2)

    def test_wrapper_still_succeeds_without_retry(self):
        result = self.client.upload_video(request())
        self.assertEqual(result.video_id, request().fingerprint()[:11])
        self.tokens.get_token.assert_called_once()
        self.transport.start_session.assert_called_once()
        self.transport.upload.assert_called_once()

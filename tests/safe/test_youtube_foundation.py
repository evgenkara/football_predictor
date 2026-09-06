"""YT-001A: synthetic credentials, mocked wire, no DB or network."""
import importlib
import json
import ssl
import traceback
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.youtube import (
    OAuthToken, RecordingTokenProvider, RecordingYouTubeTransport, YouTubeClient, YouTubeConfig,
    YouTubeRequest, YouTubeVideo, create_live_youtube_client,
)
from content_engine.delivery.youtube.client import validate_session_url
from content_engine.delivery.youtube.errors import Phase, YouTubeFailure, map_failure
from content_engine.delivery.youtube.http import MAX_RESPONSE_BYTES, YouTubeHTTPTransport

TOKEN = "synthetic-access-secret"
SECRET = "synthetic-client-secret"
REFRESH = "synthetic-refresh-secret"
URL = "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=synthetic_session"
RAW = b"\x00\x00\x00\x18ftypmp42EXACT\x00\xffMP4"


def request(**kwargs):
    return YouTubeRequest(**dict(dict(title="Title", description="Exact description", privacy_status="private",
                                     video_bytes=RAW), **kwargs))


def response(status=200, payload=None, *, raw=None, headers=None):
    body = json.dumps(payload if payload is not None else {"id": "Abc_123-xy0"}).encode() if raw is None else raw
    fields = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    fields.update(headers or {})
    result = Mock(status=status)
    result.getheader.side_effect = lambda name, default=None: fields.get(name, default)
    result.getheaders.return_value = list(fields.items())
    result.read.return_value = body
    return result


class YouTubeFoundationTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.network = []
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex"):
            self.network.append(self.enterContext(patch(target, side_effect=AssertionError("Network forbidden"))))
        self.token = OAuthToken(TOKEN, 1000)

    def tearDown(self):
        for mock in self.network:
            mock.assert_not_called()
        super().tearDown()

    def transport(self, *responses):
        connections = []
        for value in responses:
            connection = Mock()
            if isinstance(value, Exception):
                connection.getresponse.side_effect = value
            else:
                connection.getresponse.return_value = value
            connections.append(connection)
        factory = Mock(side_effect=connections)
        return YouTubeHTTPTransport(timeout_seconds=12, connection_factory=factory, clock=lambda: 1), connections, factory

    def upload_result(self, value):
        transport, connections, factory = self.transport(response(headers={"Location": URL}, raw=b""), value)
        session = transport.start_session(request(), self.token)
        return transport.upload(session, request(), self.token), connections, factory

    def assert_redacted(self, value):
        rendered = repr(value) + str(value)
        if isinstance(value, Exception):
            rendered += "".join(traceback.format_exception(value))
            self.assertIsNone(value.__context__)
        for secret in (TOKEN, SECRET, REFRESH, URL, "raw-provider-message", "Authorization", repr(RAW)):
            self.assertNotIn(secret, rendered)

    def test_import_and_config_are_lazy_without_environment(self):
        with patch.dict("os.environ", {}, clear=True):
            importlib.import_module("content_engine.delivery.youtube")
            self.assertEqual(YouTubeConfig.from_environment(), YouTubeConfig("", "", ""))
        with patch("os.environ.get", side_effect=AssertionError("env read")):
            importlib.reload(importlib.import_module("content_engine.delivery.youtube.config"))

    def test_each_missing_oauth_field_fails_only_at_explicit_construction(self):
        for missing in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
            env = {"YOUTUBE_CLIENT_ID": "synthetic-client", "YOUTUBE_CLIENT_SECRET": SECRET,
                   "YOUTUBE_REFRESH_TOKEN": REFRESH}
            del env[missing]
            with self.subTest(missing=missing):
                config = YouTubeConfig.from_environment(env)
                with self.assertRaises(AdapterConfigurationError) as caught:
                    create_live_youtube_client(config=config, token_provider=RecordingTokenProvider(), timeout_seconds=2)
                self.assert_redacted(caught.exception)

    def test_config_token_and_request_redaction(self):
        for value in (YouTubeConfig("client", SECRET, REFRESH), self.token, request()):
            self.assert_redacted(value)
        for token in (OAuthToken(TOKEN + "\r\n", 1000), OAuthToken(TOKEN, 0), OAuthToken(TOKEN, float("inf"))):
            with self.assertRaises(AdapterConfigurationError) as caught:
                token.validate(1)
            self.assert_redacted(caught.exception)

    def test_explicit_live_construction_does_no_io(self):
        client = create_live_youtube_client(config=YouTubeConfig("client", SECRET, REFRESH),
                                            token_provider=RecordingTokenProvider(), timeout_seconds=2)
        self.assertIsInstance(client, YouTubeClient)

    def test_privacy_allowlist_and_no_default(self):
        for privacy in ("private", "unlisted", "public"):
            self.assertEqual(request(privacy_status=privacy).privacy_status, privacy)
        for privacy in ("PRIVATE", "", None, "scheduled"):
            with self.assertRaises(AdapterPermanentError):
                request(privacy_status=privacy)
        with self.assertRaises(TypeError):
            YouTubeRequest(title="Title", description="", video_bytes=RAW)

    def test_mime_and_immutable_nonempty_bytes(self):
        for mime in ("video/quicktime", "video/MP4", "video/mp4; charset=utf-8"):
            with self.assertRaises(AdapterPermanentError):
                request(mime_type=mime)
        for data in (b"", bytearray(RAW), "file.mp4", None):
            with self.assertRaises(AdapterPermanentError):
                request(video_bytes=data)

    def test_title_validation(self):
        request(title="x" * 100)
        for title in ("", "  ", "x" * 101, "<title>", "title\n", "bad\x00", None):
            with self.assertRaises(AdapterPermanentError):
                request(title=title)

    def test_description_utf8_byte_limit(self):
        request(description="я" * 2500)
        for description in ("я" * 2501, "<html>", "bad\x00", "\ud800", None):
            with self.assertRaises(AdapterPermanentError):
                request(description=description)

    def test_serialization_exact_bytes_tls_and_no_url_credentials(self):
        result, connections, factory = self.upload_result(response())
        self.assertEqual(result.video_id, "Abc_123-xy0")
        start, upload = [c.request.call_args for c in connections]
        self.assertEqual(start.args[0], "POST")
        self.assertEqual(json.loads(start.kwargs["body"]), {
            "snippet": {"title": "Title", "description": "Exact description"},
            "status": {"privacyStatus": "private"}})
        self.assertEqual(start.kwargs["headers"]["X-Upload-Content-Length"], str(len(RAW)))
        self.assertEqual(start.kwargs["headers"]["X-Upload-Content-Type"], "video/mp4")
        self.assertEqual(upload.args[0], "PUT")
        self.assertIs(upload.kwargs["body"], RAW)
        for call in (start, upload):
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(int(call.kwargs["headers"]["Content-Length"]), len(call.kwargs["body"]))
            for secret in (TOKEN, SECRET, REFRESH):
                self.assertNotIn(secret, call.args[1])
        for call in factory.call_args_list:
            self.assertEqual(call.args, ("www.googleapis.com",))
            self.assertEqual(call.kwargs["timeout"], 12)
            self.assertEqual(call.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(call.kwargs["context"].check_hostname)
        for connection in connections:
            connection.set_debuglevel.assert_called_once_with(0)
            connection.request.assert_called_once()
            connection.close.assert_called_once()

    def test_strict_session_urls(self):
        self.assertEqual(validate_session_url(URL), URL)
        for url in (URL.replace("https:", "http:"), URL + "#fragment", URL + "\n", URL + "&access_token=" + TOKEN,
                    URL.replace("www.googleapis.com", "www.googleapis.com.evil.test"),
                    URL.replace("www.googleapis.com", "user@www.googleapis.com"),
                    URL.replace("www.googleapis.com", "www.googleapis.com:443"),
                    URL.replace("/videos", "/../videos"), URL.replace("upload_id=", "other="),
                    URL + "&upload_id=duplicate", URL.replace("synthetic_session", "%0a")):
            with self.subTest(url=url), self.assertRaises(AdapterPermanentError) as caught:
                validate_session_url(url)
            self.assert_redacted(caught.exception)

    def test_session_redacted_single_use_and_bound_to_bytes(self):
        transport, connections, _ = self.transport(response(headers={"Location": URL}, raw=b""))
        session = transport.start_session(request(), self.token)
        self.assert_redacted(session)
        result = transport.upload(session, request(video_bytes=b"different"), self.token)
        self.assertIsInstance(map_failure(result), AdapterPermanentError)
        result = transport.upload(session, request(), self.token)
        self.assertIsInstance(map_failure(result), AdapterPermanentError)
        self.assertEqual(len(connections), 1)

    def test_stable_id_strict_validation(self):
        for value in ("", "x" * 12, "bad id!!!!!", None, 123, TOKEN):
            with self.assertRaises(AdapterUncertainError):
                YouTubeVideo(value)

    def test_malformed_success_json_body_and_length_are_uncertain(self):
        for value in (response(payload={}), response(raw=b"raw-provider-message"), response(payload=[]),
                      response(raw=b"x" * (MAX_RESPONSE_BYTES + 1)),
                      response(headers={"Content-Length": "999"}),
                      response(headers={"Content-Type": "text/html"})):
            result, _, _ = self.upload_result(value)
            self.assertIsInstance(map_failure(result), AdapterUncertainError)
            self.assert_redacted(map_failure(result))

    def test_session_http_status_taxonomy_even_for_malformed_json(self):
        for status, error in ((401, AdapterConfigurationError), (403, AdapterConfigurationError),
                              (408, AdapterTransientError), (429, AdapterTransientError),
                              (500, AdapterTransientError), (503, AdapterTransientError),
                              (400, AdapterPermanentError), (404, AdapterPermanentError)):
            transport, _, _ = self.transport(response(status, raw=b"raw-provider-message"))
            self.assertIsInstance(map_failure(transport.start_session(request(), self.token)), error)

    def test_upload_structured_rejections_and_ambiguous_statuses(self):
        for status, error in ((401, AdapterConfigurationError), (403, AdapterConfigurationError),
                              (429, AdapterTransientError), (400, AdapterPermanentError),
                              (408, AdapterUncertainError), (500, AdapterUncertainError),
                              (503, AdapterUncertainError), (308, AdapterUncertainError),
                              (302, AdapterUncertainError)):
            result, _, factory = self.upload_result(response(status, payload={"error": {
                "code": status, "message": "raw-provider-message " + TOKEN + SECRET + REFRESH + URL}}))
            self.assertIsInstance(map_failure(result), error)
            self.assert_redacted(map_failure(result))
            self.assertEqual(factory.call_count, 2)
        result, _, _ = self.upload_result(response(401, raw=b"invalid"))
        self.assertIsInstance(map_failure(result), AdapterUncertainError)

    def test_network_before_and_after_submission(self):
        transport, connections, _ = self.transport(response())
        connections[0].connect.side_effect = OSError(TOKEN)
        self.assertIsInstance(map_failure(transport.start_session(request(), self.token)), AdapterTransientError)
        result, _, _ = self.upload_result(OSError(TOKEN + URL))
        self.assertIsInstance(map_failure(result), AdapterUncertainError)
        transport, connections, _ = self.transport(response(headers={"Location": URL}, raw=b""), response())
        session = transport.start_session(request(), self.token)
        connections[1].connect.side_effect = OSError(TOKEN)
        self.assertIsInstance(map_failure(transport.upload(session, request(), self.token)), AdapterTransientError)
        self.assertFalse(connections[1].request.called)

    def test_refresh_failures_never_publication_uncertainty(self):
        for failure, error in ((YouTubeFailure(Phase.TOKEN, configuration=True), AdapterConfigurationError),
                               (YouTubeFailure(Phase.TOKEN, 401), AdapterConfigurationError),
                               (YouTubeFailure(Phase.TOKEN, 503), AdapterTransientError),
                               (YouTubeFailure(Phase.TOKEN, network=True, ambiguous=True), AdapterTransientError)):
            transport = Mock()
            client = YouTubeClient(transport=transport, token_provider=Mock(get_token=Mock(return_value=failure)))
            with self.assertRaises(error) as caught:
                client.upload_video(request())
            self.assertFalse(transport.start_session.called)
            self.assert_redacted(caught.exception)
        client = YouTubeClient(transport=Mock(), token_provider=Mock(get_token=Mock(side_effect=OSError(REFRESH))))
        with self.assertRaises(AdapterTransientError) as caught:
            client.upload_video(request())
        self.assert_redacted(caught.exception)

    def test_recording_deterministic_no_credentials_or_raw_bytes_retained(self):
        transport = RecordingYouTubeTransport()
        client = YouTubeClient(transport=transport, token_provider=RecordingTokenProvider())
        self.assertEqual(client.upload_video(request()), client.upload_video(request()))
        self.assertEqual(len(transport.invocations), 4)
        self.assert_redacted(transport)
        self.assert_redacted(transport.invocations)
        self.assertNotEqual(client.upload_video(request()), client.upload_video(request(title="Different")))

    def test_invalid_timeout_and_session_location_fail_closed(self):
        for timeout in (0, -1, True, float("inf"), float("nan")):
            with self.assertRaises(AdapterConfigurationError):
                YouTubeHTTPTransport(timeout_seconds=timeout)
        for location in ("http://evil.test", "https://evil.test/" + TOKEN, ""):
            transport, _, _ = self.transport(response(headers={"Location": location}))
            self.assertIsInstance(map_failure(transport.start_session(request(), self.token)), AdapterPermanentError)

    def test_diagnostics_are_bounded(self):
        failure = YouTubeFailure(TOKEN, TOKEN, network=TOKEN, ambiguous=URL, configuration=SECRET)
        self.assert_redacted(failure)
        self.assertIsNone(failure.http_status)

    def test_request_write_failure_is_uncertain_without_retry(self):
        transport, connections, factory = self.transport(response(headers={"Location": URL}, raw=b""), response())
        session = transport.start_session(request(), self.token)
        connections[1].request.side_effect = OSError(TOKEN + URL)
        result = transport.upload(session, request(), self.token)
        self.assertIsInstance(map_failure(result), AdapterUncertainError)
        self.assert_redacted(map_failure(result))
        self.assertEqual(factory.call_count, 2)
        self.assertIsInstance(map_failure(transport.upload(session, request(), self.token)), AdapterPermanentError)
        self.assertEqual(factory.call_count, 2)

    def test_client_sanitizes_unexpected_transport_exceptions(self):
        recording = RecordingYouTubeTransport()
        session = recording.start_session(request(), self.token)
        for phase, expected in (("start_session", AdapterPermanentError), ("upload", AdapterUncertainError)):
            transport = Mock(start_session=Mock(return_value=session))
            getattr(transport, phase).side_effect = RuntimeError(TOKEN + URL + SECRET)
            client = YouTubeClient(transport=transport, token_provider=RecordingTokenProvider())
            with self.assertRaises(expected) as caught:
                client.upload_video(request())
            self.assert_redacted(caught.exception)

    def test_expired_token_before_upload_is_configuration(self):
        transport, _, _ = self.transport(response(headers={"Location": URL}, raw=b""))
        session = transport.start_session(request(), self.token)
        result = transport.upload(session, request(), OAuthToken(TOKEN, 0))
        self.assertIsInstance(map_failure(result), AdapterConfigurationError)

    def test_redirect_and_duplicate_location_are_not_followed(self):
        for value in (response(302, headers={"Location": URL}), response(headers={"Location": URL})):
            if value.status == 200:
                value.getheaders.return_value = [("Location", URL), ("Location", URL)]
            transport, _, factory = self.transport(value)
            self.assertIsInstance(map_failure(transport.start_session(request(), self.token)), AdapterPermanentError)
            self.assertEqual(factory.call_count, 1)

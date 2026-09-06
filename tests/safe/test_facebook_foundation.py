"""FB-001A: synthetic credentials, scripted HTTP, blocked sockets, no database."""

import http.client
import importlib
import json
import socket
import ssl
import traceback
from dataclasses import replace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from content_engine.delivery.errors import (
    AdapterConfigurationError, AdapterPermanentError, AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.facebook.client import (
    FacebookClient, FacebookPageProfile, FacebookPost, FacebookRequest, RecordingFacebookTransport,
    create_live_facebook_client,
)
from content_engine.delivery.facebook.config import FacebookConfig
from content_engine.delivery.facebook.errors import FacebookFailure, Operation, map_failure
from content_engine.delivery.facebook.http import FacebookHTTPTransport, GRAPH_HOST, MAX_RESPONSE_BYTES


TOKEN = "synthetic-facebook-page-token"
SECRET = "synthetic-provider-secret"
IMAGE = "https://media.example.test/photo.jpg?signature=synthetic-signed-url"


def config():
    return FacebookConfig(TOKEN, "12345", "v99.0")


class Response:
    def __init__(self, status=200, payload=None, raw=None):
        self.status = status
        self.raw = json.dumps(payload).encode() if raw is None else raw
        self.limits = []

    def read(self, limit):
        self.limits.append(limit)
        return self.raw[:limit]


class FacebookFoundationTests(SimpleTestCase):
    def setUp(self):
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                       "socket.socket.connect_ex", "socket.socket.sendto"):
            self.enterContext(patch(target, side_effect=AssertionError("Network forbidden")))

    def make_client(self, response=None, *, phase=None, exception=None):
        connection = Mock()
        connection.getresponse.return_value = response or Response(payload={"id": "456"})
        factory = Mock(return_value=connection)
        if phase == "factory":
            factory.side_effect = exception
        elif phase:
            getattr(connection, phase).side_effect = exception
        transport = FacebookHTTPTransport(timeout_seconds=7, connection_factory=factory)
        return FacebookClient(config(), transport=transport), factory, connection

    def assert_sanitized(self, error):
        output = "".join(traceback.format_exception(error)) + repr(vars(error))
        for value in (TOKEN, SECRET, IMAGE):
            self.assertNotIn(value, output)
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)

    def test_import_without_environment_and_lazy_config(self):
        with patch.dict("os.environ", {}, clear=True):
            # Re-execute module top-level code, not merely a cached import.
            module = importlib.reload(importlib.import_module("content_engine.delivery.facebook.config"))
            for name in ("client", "errors", "http"):
                importlib.import_module("content_engine.delivery.facebook." + name)
            with self.assertRaises(AdapterConfigurationError):
                module.FacebookConfig.from_environment()
        env = {"FACEBOOK_PAGE_ACCESS_TOKEN": TOKEN, "FACEBOOK_PAGE_ID": "12345",
               "FACEBOOK_API_VERSION": "v99.0"}
        self.assertEqual(FacebookConfig.from_environment(env), config())
        for key in env:
            with self.subTest(key=key), self.assertRaises(AdapterConfigurationError) as caught:
                FacebookConfig.from_environment({k: v for k, v in env.items() if k != key})
            self.assert_sanitized(caught.exception)
        with self.assertRaises(AdapterConfigurationError):
            FacebookConfig.from_environment({"INSTAGRAM_ACCESS_TOKEN": TOKEN,
                                           "FACEBOOK_PAGE_ID": "12345", "FACEBOOK_API_VERSION": "v99.0"})

    def test_config_validation_and_redaction(self):
        for field, values in {
            "page_access_token": ("", " ", "a\r\nb", "токен", None),
            "page_id": (TOKEN, "١٢٣", "123\n", "1/2", "1" * 65, 123, None),
            "api_version": (SECRET, "99.0", "v1.0", "v99.0/other", "v99.0\n", None),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(AdapterConfigurationError) as caught:
                    replace(config(), **{field: value})
                self.assert_sanitized(caught.exception)
        self.assertEqual(repr(config()), "FacebookConfig(<redacted>)")
        self.assertNotIn(IMAGE, repr(FacebookRequest(Operation.PUBLISH_IMAGE, IMAGE, SECRET)))
        self.assertNotIn(SECRET, repr(FacebookPageProfile("12345", SECRET)))

    def test_explicit_construction_has_no_io_and_timeout_is_required(self):
        factory = Mock()
        FacebookHTTPTransport(timeout_seconds=1, connection_factory=factory)
        factory.assert_not_called()
        self.assertIsInstance(create_live_facebook_client(config(), timeout_seconds=1), FacebookClient)
        with self.assertRaises(TypeError):
            create_live_facebook_client(config())
        for value in (0, -1, True, "10", float("nan"), float("inf"), None):
            with self.subTest(value=value), self.assertRaises(AdapterConfigurationError):
                FacebookHTTPTransport(timeout_seconds=value)

    def test_profile_serialization_tls_and_bearer_header(self):
        client, factory, connection = self.make_client(Response(payload={"id": "12345", "name": "Magicscore"}))
        self.assertEqual(client.get_page_profile(), FacebookPageProfile("12345", "Magicscore"))
        args, kwargs = connection.request.call_args
        self.assertEqual(args, ("GET", "/v99.0/12345?fields=id%2Cname"))
        self.assertIsNone(kwargs["body"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn(TOKEN, args[1])
        self.assertEqual(factory.call_args.args, ("graph.facebook.com",))
        self.assertEqual(GRAPH_HOST, "graph.facebook.com")
        options = factory.call_args.kwargs
        self.assertEqual(options["timeout"], 7)
        self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(options["context"].check_hostname)
        connection.set_debuglevel.assert_called_once_with(0)
        connection.close.assert_called_once_with()

    def test_publish_serialization_and_stable_photo_id(self):
        caption = "Матч ⚽\nA & B + 100% = перемога"
        client, factory, connection = self.make_client(Response(payload={"id": "456", "post_id": "12345_789"}))
        self.assertEqual(client.publish_image(image_url=IMAGE, caption=caption), FacebookPost("456"))
        args, kwargs = connection.request.call_args
        self.assertEqual(args, ("POST", "/v99.0/12345/photos"))
        self.assertEqual(parse_qs(kwargs["body"].decode()),
                         {"url": [IMAGE], "caption": [caption], "published": ["true"]})
        self.assertEqual(urlsplit(args[1]).query, "")
        self.assertNotIn(TOKEN, args[1] + kwargs["body"].decode())
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        factory.assert_called_once()
        connection.request.assert_called_once()

    def test_invalid_image_urls_and_caption_fail_before_transport(self):
        transport = Mock()
        client = FacebookClient(config(), transport=transport)
        for url in (None, "http://media.test/a", "file:///a", "https:///a", "https://localhost/a",
                    "https://127.0.0.1/a", "https://10.0.0.1/a", "https://[::1]/a",
                    f"https://{TOKEN}@media.test/a", "https://media.test:bad/a",
                    "https://media.test/a\n", "https://media.test/a#fragment"):
            with self.subTest(url=url), self.assertRaises(AdapterConfigurationError) as caught:
                client.publish_image(image_url=url)
            self.assert_sanitized(caught.exception)
        with self.assertRaises(AdapterConfigurationError):
            client.publish_image(image_url=IMAGE, caption={"secret": SECRET})
        transport.execute.assert_not_called()

    def test_success_response_id_and_profile_validation(self):
        for identifier in (None, 456, True, "", TOKEN, "١٢٣", "456\n", "123_456", "1" * 65):
            client, _, _ = self.make_client(Response(payload={"id": identifier}))
            with self.subTest(identifier=identifier), self.assertRaises(AdapterUncertainError) as caught:
                client.publish_image(image_url=IMAGE)
            self.assert_sanitized(caught.exception)
        for payload in ({"id": "12345"}, {"id": "12345", "name": []},
                        {"id": "12345", "name": "a\nb"}, {"id": "999", "name": "Other"}):
            client, _, _ = self.make_client(Response(payload=payload))
            with self.assertRaises(AdapterPermanentError):
                client.get_page_profile()

    def test_malformed_json_shapes_and_size_limit(self):
        for raw in (b"not json " + TOKEN.encode(), b"[]", b"null", b'"text"', b"{}", b"\xff",
                    b"x" * (MAX_RESPONSE_BYTES + 1)):
            for publishing in (False, True):
                response = Response(raw=raw)
                client, _, connection = self.make_client(response)
                with self.subTest(raw_length=len(raw), publishing=publishing), self.assertRaises(
                    AdapterUncertainError if publishing else AdapterPermanentError
                ) as caught:
                    client.publish_image(image_url=IMAGE) if publishing else client.get_page_profile()
                self.assert_sanitized(caught.exception)
                self.assertEqual(response.limits, [MAX_RESPONSE_BYTES + 1])
                connection.request.assert_called_once()

    def test_http_graph_error_taxonomy(self):
        cases = [(401, 190, AdapterConfigurationError), (403, 200, AdapterConfigurationError),
                 (400, 10, AdapterConfigurationError), (400, 102, AdapterConfigurationError),
                 (400, 190, AdapterConfigurationError), (400, 200, AdapterConfigurationError),
                 (429, 4, AdapterTransientError), (408, 2, AdapterTransientError),
                 (500, 2, AdapterTransientError), (503, 2, AdapterTransientError),
                 (400, 100, AdapterPermanentError), (404, 100, AdapterPermanentError)]
        for status, code, expected in cases:
            for publishing in (False, True):
                payload = {"error": {"code": code, "error_subcode": 33, "message": TOKEN + SECRET + IMAGE,
                                     "type": "OAuthException", "access_token": TOKEN}}
                client, _, connection = self.make_client(Response(status, payload))
                error_class = AdapterUncertainError if publishing and status in (408, 500, 503) else expected
                with self.subTest(status=status, code=code, publishing=publishing), self.assertRaises(error_class) as caught:
                    client.publish_image(image_url=IMAGE) if publishing else client.get_page_profile()
                self.assert_sanitized(caught.exception)
                self.assertEqual(caught.exception.failure.http_status, status)
                connection.request.assert_called_once()

    def test_unstructured_rejection_redirect_and_conflicting_id_are_uncertain(self):
        for response in (Response(302, {}), Response(500, {}), Response(403, {}),
                         Response(400, {"error": {"code": 100}, "id": "456"}),
                         Response(400, {"error": {"code": 100}, "post_id": "12345_456"}),
                         Response(200, {"error": {"code": 100}})):
            client, factory, connection = self.make_client(response)
            with self.assertRaises(AdapterUncertainError) as caught:
                client.publish_image(image_url=IMAGE)
            self.assertFalse(caught.exception.retryable)
            factory.assert_called_once()
            connection.request.assert_called_once()

    def test_network_failures_before_and_after_request_start(self):
        for phase in ("factory", "request", "getresponse"):
            for exception in (OSError(TOKEN), http.client.RemoteDisconnected(SECRET), RuntimeError(IMAGE)):
                client, factory, connection = self.make_client(phase=phase, exception=exception)
                expected = (AdapterUncertainError if phase != "factory" else
                            AdapterTransientError if isinstance(exception, OSError) else AdapterPermanentError)
                with self.subTest(phase=phase, exception=type(exception)), self.assertRaises(expected) as caught:
                    client.publish_image(image_url=IMAGE)
                self.assert_sanitized(caught.exception)
                factory.assert_called_once()
                self.assertLessEqual(connection.request.call_count, 1)
        client, _, _ = self.make_client(phase="getresponse", exception=OSError(TOKEN))
        with self.assertRaises(AdapterTransientError):
            client.get_page_profile()

    def test_injected_transport_exceptions_and_network_failure_are_sanitized(self):
        for result in (OSError(TOKEN), RuntimeError(SECRET), {"raw": TOKEN}, FacebookFailure(network_failure=True)):
            transport = Mock()
            if isinstance(result, Exception):
                transport.execute.side_effect = result
            else:
                transport.execute.return_value = result
            client = FacebookClient(config(), transport=transport)
            with self.assertRaises(AdapterUncertainError) as caught:
                client.publish_image(image_url=IMAGE)
            self.assert_sanitized(caught.exception)

    def test_allowlisted_diagnostics(self):
        for value in (TOKEN, SECRET, {}, True, -1, 2**31, None):
            failure = FacebookFailure(operation=value, http_status=value, code=value, error_subcode=value,
                                      is_transient=TOKEN, network_failure=TOKEN, ambiguous_publish=TOKEN,
                                      request_started=TOKEN)
            self.assertIsNone(failure.code)
            self.assertIsNone(failure.http_status)
            self.assertIsNone(failure.request_started)
            self.assertFalse(failure.is_transient)
            self.assert_sanitized(map_failure(failure))
        failure = FacebookFailure.from_graph({"error": {"code": 100, "is_transient": True,
                                             "message": TOKEN}}, operation=Operation.PROFILE, http_status=400)
        self.assertIsInstance(map_failure(failure), AdapterTransientError)
        self.assertIsInstance(map_failure(replace(failure, code=190)), AdapterConfigurationError)

    def test_recording_is_deterministic_offline_and_does_not_record_payload(self):
        transport = RecordingFacebookTransport()
        client = FacebookClient(config(), transport=transport)
        self.assertEqual(client.get_page_profile().id, "12345")
        first = client.publish_image(image_url=IMAGE, caption=SECRET)
        self.assertEqual(first, client.publish_image(image_url=IMAGE, caption=SECRET))
        self.assertNotEqual(first, client.publish_image(image_url=IMAGE, caption="different"))
        self.assertEqual(transport.operations, (Operation.PROFILE,) + (Operation.PUBLISH_IMAGE,) * 3)
        self.assertNotIn(IMAGE, repr(vars(transport)))
        self.assertNotIn(SECRET, repr(vars(transport)))
        self.assertNotIn(TOKEN, repr(vars(transport)))

    def test_cleanup_failure_keeps_confirmed_success(self):
        client, _, _ = self.make_client(phase="close", exception=OSError(TOKEN))
        self.assertEqual(client.publish_image(image_url=IMAGE), FacebookPost("456"))

    def test_read_failure_after_response_headers_is_uncertain_without_retry(self):
        response = Mock(status=200)
        response.read.side_effect = http.client.IncompleteRead(TOKEN.encode())
        client, factory, connection = self.make_client(response)
        with self.assertRaises(AdapterUncertainError) as caught:
            client.publish_image(image_url=IMAGE)
        self.assert_sanitized(caught.exception)
        self.assertFalse(caught.exception.retryable)
        factory.assert_called_once()
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_unsupported_operation_is_rejected_without_echo(self):
        with self.assertRaises(AdapterConfigurationError) as caught:
            FacebookRequest(TOKEN)
        self.assert_sanitized(caught.exception)

    def test_http_revalidates_media_before_creating_connection(self):
        factory = Mock()
        transport = FacebookHTTPTransport(timeout_seconds=7, connection_factory=factory)
        failure = transport.execute(FacebookRequest(Operation.PUBLISH_IMAGE, "http://invalid.test"), config=config())
        self.assertIsInstance(map_failure(failure), AdapterPermanentError)
        self.assertFalse(failure.request_started)
        factory.assert_not_called()

    def test_network_is_blocked(self):
        with self.assertRaisesRegex(AssertionError, "Network forbidden"):
            socket.create_connection(("graph.facebook.com", 443))

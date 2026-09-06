"""LIVE-001B: real serialization and adapter flows over strictly offline IO."""

import hashlib
import http.client
import json
import ssl
import traceback
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, TestCase
from PIL import Image

from content_engine.delivery import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterPermanentError,
    AdapterTransientError, AdapterUncertainError, PlatformAdapterRegistry, process_publication_job,
)
from content_engine.delivery.instagram.adapter import InstagramPlatformAdapter, LocalArtifactReader
from content_engine.delivery.instagram.client import Container, ContainerStatus, InstagramClient, Operation
from content_engine.delivery.instagram.errors import FailureOperation
from content_engine.delivery.instagram.http import GRAPH_HOST, MAX_RESPONSE_BYTES, InstagramHTTPTransport
from content_engine.delivery.instagram.readiness import PollingPolicy, wait_until_ready
from content_engine.delivery.instagram.tokens import LongLivedToken, TokenRefreshPolicy
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.staging import InMemoryMediaStaging, PinnedMedia
from content_engine.models import ContentItem, DeliveryAttempt, PublicationJob
from content_engine.services.publications import (
    PublicationPackage, build_publication_package, create_publication_job, schedule_publication_job,
)
from tests.safe.test_content_publications import NOW, PublicationFixtureMixin
from tests.safe.test_instagram_foundation import NoNetworkMixin, TOKEN, SECRET, config


SIGNED_URL = "https://media.example.test/asset?signature=synthetic-signed-sentinel"


class Response:
    def __init__(self, status=200, payload=None, *, raw=None):
        self.status = status
        self.raw = json.dumps(payload if payload is not None else {}).encode() if raw is None else raw

    def read(self, limit):
        return self.raw[:limit]


class HTTPFactory:
    """Each connection consumes one scripted response; no socket implementation."""

    def __init__(self, *responses, events=None, close_error=False):
        self.responses = list(responses)
        self.requests = []
        self.options = []
        self.closed = 0
        self.events = [] if events is None else events
        self.close_error = close_error

    def __call__(self, host, **options):
        self.options.append((host, options))
        owner = self

        class Connection:
            def set_debuglevel(self, level):
                assert level == 0

            def request(self, method, path, *, body, headers):
                owner.requests.append((method, path, body, headers))
                owner.events.append(("http", method, urlsplit(path).path))

            def getresponse(self):
                response = owner.responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response

            def close(self):
                owner.closed += 1
                if owner.close_error:
                    raise OSError(SIGNED_URL)

        return Connection()


def client_for(factory):
    transport = InstagramHTTPTransport(timeout_seconds=7, connection_factory=factory, clock=lambda: NOW)
    return InstagramClient(config(), transport=transport)


def container_response(identifier="101"):
    return Response(payload={"id": identifier})


def status_response(status="FINISHED"):
    return Response(payload={"status_code": status})


class HTTPTransportTests(NoNetworkMixin, SimpleTestCase):
    def test_profile_get_version_auth_timeout_tls_and_parsing(self):
        factory = HTTPFactory(Response(payload={"user_id": "12345", "username": "offline_user"}))
        profile = client_for(factory).get_account_profile()
        self.assertEqual((profile.user_id, profile.username), ("12345", "offline_user"))
        method, path, body, headers = factory.requests[0]
        self.assertEqual((method, path, body), ("GET", "/v99.0/me?fields=user_id%2Cusername", None))
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        host, options = factory.options[0]
        self.assertEqual((host, options["timeout"]), (GRAPH_HOST, 7))
        self.assertEqual(options["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(options["context"].check_hostname)
        self.assertEqual(factory.closed, 1)
        self.assertNotIn(TOKEN, path)
        self.assertNotIn(SECRET, repr(factory.requests))

    def test_image_request_keeps_signed_url_in_form_body(self):
        factory = HTTPFactory(container_response())
        result = client_for(factory).create_image_container(image_url=SIGNED_URL, caption="Точный caption & #tag")
        method, path, body, _ = factory.requests[0]
        self.assertEqual(result.id, "101")
        self.assertEqual((method, path), ("POST", "/v99.0/12345/media"))
        self.assertEqual(parse_qs(body.decode()), {"image_url": [SIGNED_URL], "caption": ["Точный caption & #tag"]})
        self.assertNotIn(TOKEN.encode(), body)

    def test_video_reel_and_carousel_child_serialization(self):
        factory = HTTPFactory(container_response(), container_response(), container_response())
        client = client_for(factory)
        client.create_video_container(video_url=SIGNED_URL, caption="reel")
        client.create_video_container(video_url=SIGNED_URL, is_carousel_item=True)
        client.create_image_container(image_url=SIGNED_URL, is_carousel_item=True)
        bodies = [parse_qs(request[2].decode()) for request in factory.requests]
        self.assertEqual(bodies[0], {"video_url": [SIGNED_URL], "media_type": ["REELS"], "caption": ["reel"]})
        self.assertEqual(bodies[1], {"video_url": [SIGNED_URL], "media_type": ["VIDEO"], "is_carousel_item": ["true"]})
        self.assertEqual(bodies[2], {"image_url": [SIGNED_URL], "is_carousel_item": ["true"]})

    def test_parent_preserves_child_order_and_publish_uses_creation_id(self):
        factory = HTTPFactory(container_response("500"), container_response("900"))
        client = client_for(factory)
        parent = client.create_carousel_container(children=(Container("200"), Container("100")), caption="parent")
        published = client.publish_container(parent)
        self.assertEqual(parse_qs(factory.requests[0][2].decode()), {
            "media_type": ["CAROUSEL"], "children": ["200,100"], "caption": ["parent"],
        })
        self.assertEqual(factory.requests[1][1], "/v99.0/12345/media_publish")
        self.assertEqual(parse_qs(factory.requests[1][2].decode()), {"creation_id": ["500"]})
        self.assertEqual(published.id, "900")

    def test_status_request_parses_all_five_states(self):
        factory = HTTPFactory(*(status_response(status.value) for status in ContainerStatus))
        client = client_for(factory)
        self.assertEqual([client.get_container_status(Container("101")) for _ in ContainerStatus], list(ContainerStatus))
        self.assertTrue(all(request[1] == "/v99.0/101?fields=status_code" for request in factory.requests))

    def test_refresh_uses_explicit_token_and_parses_lifetime(self):
        fresh = "synthetic-refreshed-token"
        factory = HTTPFactory(Response(payload={"access_token": fresh, "expires_in": 3600, "token_type": "bearer"}))
        old = LongLivedToken("synthetic-refresh-input", NOW - timedelta(days=2))
        result = client_for(factory).refresh_long_lived_token(
            old, policy=TokenRefreshPolicy(timedelta(days=1), timedelta(days=5)), now=NOW
        )
        method, path, body, headers = factory.requests[0]
        self.assertEqual((method, urlsplit(path).path, body), ("GET", "/refresh_access_token", None))
        self.assertEqual(parse_qs(urlsplit(path).query), {"grant_type": ["ig_refresh_token"], "access_token": [old.value]})
        self.assertEqual(headers["Authorization"], f"Bearer {old.value}")
        self.assertEqual((result.value, result.issued_at, result.expires_at), (fresh, NOW, NOW + timedelta(hours=1)))
        self.assertNotIn(fresh, repr(result))

    def test_error_mapping_is_conservative_and_request_is_never_retried(self):
        cases = [(429, 4, False, AdapterTransientError), (500, 1, False, AdapterTransientError),
                 (503, 2, False, AdapterTransientError), (408, 1, False, AdapterTransientError),
                 (400, 190, False, AdapterConfigurationError), (401, 0, False, AdapterConfigurationError),
                 (403, 0, False, AdapterConfigurationError), (400, 10, False, AdapterConfigurationError),
                 (400, 200, False, AdapterConfigurationError),
                 (400, 100, True, AdapterTransientError), (400, 100, False, AdapterPermanentError)]
        for status, code, transient, expected in cases:
            factory = HTTPFactory(Response(status, {"error": {"type": "OAuthException", "code": code,
                                                              "error_subcode": 463, "is_transient": transient,
                                                              "message": TOKEN + SECRET + SIGNED_URL}}))
            with self.subTest(status=status, code=code), self.assertRaises(expected) as caught:
                client_for(factory).get_account_profile()
            diagnostic = caught.exception.failure
            self.assertEqual((diagnostic.http_status, diagnostic.code, diagnostic.error_subcode), (status, code, 463))
            self.assertEqual(len(factory.requests), 1)
            for secret in (TOKEN, SECRET, SIGNED_URL):
                self.assertNotIn(secret, repr(vars(caught.exception)))

    def test_malformed_json_shapes_and_unknown_status_fail_closed(self):
        for response in (Response(raw=b"not json"), Response(payload=[]), Response(payload={"id": TOKEN}),
                         Response(payload={"id": 123}), Response(raw=b"x" * (MAX_RESPONSE_BYTES + 1))):
            with self.subTest(response=response), self.assertRaises(AdapterPermanentError):
                client_for(HTTPFactory(response)).create_image_container(image_url=SIGNED_URL)
        with self.assertRaises(AdapterPermanentError):
            client_for(HTTPFactory(status_response("UNRECOGNIZED"))).get_container_status(Container("101"))

    def test_redirect_is_not_followed(self):
        factory = HTTPFactory(Response(302, {}), container_response())
        with self.assertRaises(AdapterPermanentError):
            client_for(factory).create_image_container(image_url=SIGNED_URL)
        self.assertEqual(len(factory.requests), 1)

    def test_publish_ambiguity_for_network_5xx_and_malformed_success(self):
        responses = [TimeoutError(TOKEN + SECRET + SIGNED_URL), http.client.RemoteDisconnected(SIGNED_URL),
                     Response(503, {"error": {"code": 2, "is_transient": True}}),
                     Response(408, {"error": {"code": 1}}), Response(raw=b"not-json"),
                     Response(payload={}), Response(payload={"id": TOKEN}), Response(302, {})]
        for response in responses:
            factory = HTTPFactory(response)
            with self.subTest(response=type(response)), self.assertRaises(AdapterUncertainError) as caught:
                client_for(factory).publish_container(Container("101"))
            self.assertFalse(caught.exception.retryable)
            self.assertEqual(caught.exception.failure.container_id, "101")
            self.assertEqual(len(factory.requests), 1)

    def test_explicit_publish_rejection_remains_retryable_or_permanent(self):
        for status, code, expected in ((429, 4, AdapterTransientError), (400, 100, AdapterPermanentError)):
            factory = HTTPFactory(Response(status, {"error": {"code": code}}))
            with self.assertRaises(expected):
                client_for(factory).publish_container(Container("101"))

    def test_no_wire_logging_or_secret_exception_context(self):
        output = StringIO()
        factory = HTTPFactory(OSError(TOKEN + SECRET + SIGNED_URL))
        with self.assertNoLogs(), redirect_stdout(output), redirect_stderr(output):
            with self.assertRaises(AdapterTransientError) as caught:
                client_for(factory).create_image_container(image_url=SIGNED_URL)
        error = caught.exception
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        diagnostics = output.getvalue() + "".join(traceback.format_exception(error)) + repr(vars(error))
        for secret in (TOKEN, SECRET, SIGNED_URL):
            self.assertNotIn(secret, diagnostics)

    def test_close_failure_cannot_discard_published_result(self):
        factory = HTTPFactory(container_response("900"), close_error=True)
        self.assertEqual(client_for(factory).publish_container(Container("101")).id, "900")

    def test_timeout_validation(self):
        for value in (0, -1, float("inf"), float("nan"), True, None):
            with self.assertRaises(AdapterConfigurationError):
                InstagramHTTPTransport(timeout_seconds=value)


class FakeTime:
    def __init__(self):
        self.elapsed = 0
        self.sleeps = []

    def monotonic(self):
        return self.elapsed

    def sleep(self, duration):
        self.sleeps.append(duration)
        self.elapsed += duration

    def now(self):
        return NOW + timedelta(seconds=self.elapsed)


class ReadinessTests(NoNetworkMixin, SimpleTestCase):
    def run_poll(self, *statuses, policy=PollingPolicy(), deadline=None):
        self.time = FakeTime()
        self.client = Mock()
        self.client.get_container_status.side_effect = statuses
        wait_until_ready(self.client, Container("101"), policy=policy,
                         monotonic=self.time.monotonic, sleeper=self.time.sleep, deadline=deadline)

    def test_finished_needs_no_sleep(self):
        self.run_poll(ContainerStatus.FINISHED)
        self.assertEqual(self.time.sleeps, [])

    def test_in_progress_then_finished(self):
        self.run_poll(ContainerStatus.IN_PROGRESS, ContainerStatus.FINISHED)
        self.assertEqual(self.time.sleeps, [1])
        self.assertEqual(self.client.get_container_status.call_count, 2)

    def test_error_expired_and_unknown_are_permanent(self):
        for status in (ContainerStatus.ERROR, ContainerStatus.EXPIRED, "unknown"):
            with self.assertRaises(AdapterPermanentError):
                self.run_poll(status)

    def test_published_requires_reconciliation(self):
        with self.assertRaises(AdapterUncertainError) as caught:
            self.run_poll(ContainerStatus.PUBLISHED)
        self.assertEqual(caught.exception.failure.container_id, "101")
        self.client.publish_container.assert_not_called()

    def test_attempt_and_time_budgets(self):
        with self.assertRaises(AdapterTransientError):
            self.run_poll(*([ContainerStatus.IN_PROGRESS] * 3), policy=PollingPolicy(max_attempts=3))
        self.assertEqual(self.client.get_container_status.call_count, 3)
        self.assertEqual(self.time.sleeps, [1, 1])
        with self.assertRaises(AdapterTransientError):
            self.run_poll(ContainerStatus.IN_PROGRESS, policy=PollingPolicy(interval_seconds=5), deadline=2)
        self.assertEqual(self.time.sleeps, [2])
        self.assertEqual(self.client.get_container_status.call_count, 1)


class TrackingStaging(InMemoryMediaStaging):
    def __init__(self, events):
        super().__init__()
        self.events = events
        self.staged = []
        self.fail_revoke = False

    def stage(self, media, **kwargs):
        staged = replace(super().stage(media, **kwargs), url=SIGNED_URL)
        self.events.append(("stage", media.source.artifact_path))
        self.staged.append((staged, media))
        return staged

    def revoke(self, identity):
        self.events.append(("revoke", identity))
        if self.fail_revoke:
            raise OSError(SIGNED_URL)
        super().revoke(identity)


class AdapterTests(NoNetworkMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.time = FakeTime()
        self.events = []
        self.staging = TrackingStaging(self.events)
        output = BytesIO()
        Image.new("RGB", (10, 10), "red").save(output, format="PNG")
        self.png = output.getvalue()

    def package(self, kind="single_image"):
        names = ("z.png", "a.png") if kind == "carousel" else (("v.mp4",) if kind == "video" else ("z.png",))
        paths = tuple(f"artifacts/content/graphics/{name}" for name in names)
        media_type = "video/mp4" if kind == "video" else "image/png"
        master = b"synthetic-mp4" if kind == "video" else self.png
        self.pins = tuple(PinnedMedia("a" * 64, path, hashlib.sha256(master).hexdigest(), media_type) for path in paths)
        self.reader = Mock(return_value=master)
        return PublicationPackage(1, 2, "instagram", {"single_image": "feed", "video": "reel", "carousel": "carousel"}[kind],
                                  kind, paths, None, "exact caption", NOW, "publication:synthetic", title="", visibility="")

    def adapter(self, *responses):
        self.http = HTTPFactory(*responses, events=self.events)
        return InstagramPlatformAdapter(
            client=client_for(self.http), staging=self.staging, resolver=lambda package: self.pins,
            reader=self.reader, clock=self.time.now, monotonic=self.time.monotonic, sleeper=self.time.sleep,
            staging_ttl=timedelta(hours=24), polling=PollingPolicy(max_attempts=2),
        )

    def test_single_image_derivative_success_and_revoke_after_publish(self):
        package = self.package()
        adapter = self.adapter(container_response(), status_response("IN_PROGRESS"), status_response(), container_response("900"))
        result = adapter.publish(package)
        staged, media = self.staging.staged[0]
        self.assertEqual(media.source, self.pins[0])
        self.assertEqual(media.media_type, "image/jpeg")
        self.assertNotEqual(media.sha256, self.pins[0].sha256)
        self.pins[0].verify(self.png)
        self.assertEqual((result.success, result.external_publication_id, result.external_url), (True, "900", None))
        self.assertEqual(result.metadata, {"staging_cleanup": "complete"})
        self.assertEqual(self.events[-1], ("revoke", staged.identity))
        self.assertEqual(self.events[-2], ("http", "POST", "/v99.0/12345/media_publish"))
        self.assertEqual(self.time.sleeps, [1])
        with self.assertRaises(AdapterPermanentError):
            self.staging.read(staged.identity, now=self.time.now())

    def test_video_stages_exact_master_without_derivative(self):
        package = self.package("video")
        result = self.adapter(container_response(), status_response(), container_response("900")).publish(package)
        _, media = self.staging.staged[0]
        self.assertEqual((media.content, media.media_type, media.conversion), (b"synthetic-mp4", "video/mp4", None))
        self.assertTrue(result.success)
        self.assertEqual(parse_qs(self.http.requests[0][2].decode())["media_type"], ["REELS"])

    def test_carousel_keeps_cp001_order_and_publishes_parent_only(self):
        package = self.package("carousel")
        adapter = self.adapter(container_response("200"), status_response(), container_response("100"),
                               status_response(), container_response("500"), status_response(), container_response("900"))
        adapter.publish(package)
        self.assertEqual(tuple(media.source.artifact_path for _, media in self.staging.staged), package.artifact_paths)
        self.assertEqual(parse_qs(self.http.requests[4][2].decode())["children"], ["200,100"])
        self.assertEqual(parse_qs(self.http.requests[6][2].decode()), {"creation_id": ["500"]})
        self.assertEqual(sum(request[1].endswith("media_publish") for request in self.http.requests), 1)

    def test_pending_or_ambiguous_media_is_not_revoked(self):
        for responses, expected in (
            ((container_response(), status_response("IN_PROGRESS"), status_response("IN_PROGRESS")), AdapterTransientError),
            ((container_response(), status_response(), TimeoutError(SIGNED_URL)), AdapterUncertainError),
            ((container_response(), status_response("PUBLISHED")), AdapterUncertainError),
        ):
            self.events.clear()
            package = self.package()
            with self.assertRaises(expected):
                self.adapter(*responses).publish(package)
            self.assertFalse(any(event[0] == "revoke" for event in self.events))
            staged, media = self.staging.staged[-1]
            self.assertEqual(self.staging.read(staged.identity, now=self.time.now()), media.content)

    def test_controlled_permanent_failure_revokes_staging(self):
        package = self.package()
        with self.assertRaises(AdapterPermanentError):
            self.adapter(container_response(), status_response("ERROR")).publish(package)
        self.assertEqual(self.events[-1][0], "revoke")
        self.assertFalse(any(request[1].endswith("media_publish") for request in self.http.requests))

    def test_cleanup_failure_does_not_turn_confirmed_publication_into_retry(self):
        package = self.package()
        self.staging.fail_revoke = True
        result = self.adapter(container_response(), status_response(), container_response("900")).publish(package)
        self.assertEqual(result.metadata, {"staging_cleanup": "deferred"})
        self.assertTrue(result.success)

    def test_adapter_preserves_safe_graph_diagnostics_without_exception_chain(self):
        package = self.package()
        rejection = Response(400, {"error": {"code": 100, "error_subcode": 33,
                             "message": TOKEN + SECRET + SIGNED_URL + "Authorization"}})
        with self.assertRaises(AdapterPermanentError) as caught:
            self.adapter(container_response(), status_response(), rejection).publish(package)
        error = caught.exception
        self.assertEqual(str(error), "Instagram publishing failed (classification=permanent, "
                         "http_status=400, code=100, subcode=33, is_transient=false, container_id=101).")
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        for value in (TOKEN, SECRET, SIGNED_URL, "Authorization"):
            self.assertNotIn(value, "".join(traceback.format_exception(error)))
        self.assertFalse(error.retryable)

    def test_modified_master_or_reordered_pins_fail_before_http(self):
        package = self.package("carousel")
        adapter = self.adapter()
        self.pins = tuple(reversed(self.pins))
        with self.assertRaises(AdapterCapabilityError):
            adapter.publish(package)
        self.pins = tuple(reversed(self.pins))
        self.reader.return_value = b"modified"
        with self.assertRaises(AdapterPermanentError):
            adapter.publish(package)
        self.assertEqual(self.http.requests, [])
        self.assertEqual(self.staging.staged, [])

    def test_dependency_errors_are_redacted_and_have_no_original_context(self):
        package = self.package()
        adapter = self.adapter()
        for error in (OSError(SIGNED_URL), AdapterPermanentError(TOKEN + SECRET + SIGNED_URL)):
            self.reader.side_effect = error
            with self.assertRaises(AdapterPermanentError) as caught:
                adapter.publish(package)
            self.assertIsNone(caught.exception.__context__)
            for secret in (TOKEN, SECRET, SIGNED_URL):
                self.assertNotIn(secret, "".join(traceback.format_exception(caught.exception)))

    def test_whole_delivery_budget_stops_before_publish(self):
        package = self.package()
        adapter = self.adapter(container_response(), status_response())
        original = self.http.responses[1].read
        def late_read(limit):
            self.time.elapsed = 601
            return original(limit)
        self.http.responses[1].read = late_read
        with self.assertRaises(AdapterTransientError):
            adapter.publish(package)
        self.assertFalse(any(request[1].endswith("media_publish") for request in self.http.requests))

    def test_local_reader_verifies_pinned_file_and_rejects_escape(self):
        self.package()
        with TemporaryDirectory() as directory, TemporaryDirectory() as outside:
            root = Path(directory)
            path = root / self.pins[0].artifact_path
            path.parent.mkdir(parents=True)
            path.write_bytes(self.png)
            reader = LocalArtifactReader(root)
            self.assertEqual(reader(self.pins[0]), self.png)
            path.write_bytes(b"modified")
            with self.assertRaises(AdapterPermanentError):
                reader(self.pins[0])
            outside_file = Path(outside) / "outside.png"
            outside_file.write_bytes(self.png)
            link = path.parent / "link.png"
            link.symlink_to(outside_file)
            with self.assertRaises(AdapterPermanentError):
                reader(replace(self.pins[0], artifact_path=str(link.relative_to(root))))


class WorkerIntegrationTests(NoNetworkMixin, PublicationFixtureMixin, TestCase):
    def test_ambiguous_publish_finishes_uncertain_failed_and_is_not_reclaimed(self):
        self.run_delivery(TimeoutError(TOKEN + SIGNED_URL), uncertain=True)

    def test_http_success_finishes_published_with_real_response_id(self):
        self.run_delivery(container_response("900"), uncertain=False)

    def test_confirmed_publish_stays_published_when_revoke_fails(self):
        self.run_delivery(container_response("900"), uncertain=False, fail_revoke=True)

    def run_delivery(self, final_response, *, uncertain, fail_revoke=False):
        output = BytesIO()
        Image.new("RGB", (10, 10), "blue").save(output, format="PNG")
        master = output.getvalue()
        item = self.create_content(ContentItem.ContentType.PREDICTION_OF_DAY, "live001b")
        graphic = self.create_graphic(item, "live001b", sha256=hashlib.sha256(master).hexdigest())
        job = create_publication_job(content_item=item, artifact=graphic, destination="instagram", placement="feed")
        job = schedule_publication_job(self.approve(job), scheduled_for=NOW)
        package = build_publication_package(job)
        # A newer graphic must never displace this job's selected master.
        self.create_graphic(item, "live001b-newer", sha256="b" * 64)
        time = FakeTime()
        events = []
        staging = TrackingStaging(events)
        staging.fail_revoke = fail_revoke
        factory = HTTPFactory(container_response(), status_response(), final_response)
        reader = Mock(return_value=master)
        adapter = InstagramPlatformAdapter(client=client_for(factory), staging=staging, resolver=resolve_pinned_media,
                                           reader=reader, clock=time.now, monotonic=time.monotonic, sleeper=time.sleep,
                                           staging_ttl=timedelta(hours=24))
        registry = PlatformAdapterRegistry()
        self.assertEqual(registry.registered_destinations, ())
        registry.register(adapter)  # Explicitly local to this offline test only.
        result = process_publication_job(job.pk, registry, now=NOW)
        job.refresh_from_db()
        attempt = DeliveryAttempt.objects.get(publication_job=job)
        self.assertEqual(reader.call_args.args[0].artifact_path, package.artifact_paths[0])
        self.assertEqual(job.attempt_count, 1)
        self.assertIsNone(job.next_attempt_at)
        self.assertEqual(job.status, PublicationJob.Status.FAILED if uncertain else PublicationJob.Status.PUBLISHED)
        self.assertEqual(attempt.status, DeliveryAttempt.Status.UNCERTAIN if uncertain else DeliveryAttempt.Status.SUCCEEDED)
        self.assertEqual(result.outcome, "failed" if uncertain else "published")
        if uncertain:
            self.assertEqual(attempt.error_classification, "uncertain_delivery")
            self.assertFalse(attempt.retryable)
            self.assertIn("101", attempt.error_message)
            self.assertEqual(job.external_post_id, "")
            self.assertFalse(any(event[0] == "revoke" for event in events))
        else:
            self.assertEqual(job.external_post_id, "900")
            self.assertEqual(job.external_url, "")
            self.assertEqual(events[-1][0], "revoke")
            self.assertEqual(attempt.error_message, "")
            self.assertEqual(job.last_error, "")
            self.assertFalse(attempt.retryable)
        for secret in (TOKEN, SECRET, SIGNED_URL):
            self.assertNotIn(secret, attempt.error_message + job.last_error)
        repeated = process_publication_job(job.pk, registry, now=NOW + timedelta(days=1))
        self.assertEqual(repeated.outcome, "skipped")
        self.assertEqual(sum(request[1].endswith("media_publish") for request in factory.requests), 1)

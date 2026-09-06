"""Offline LIVE-001A contracts; all credential values below are synthetic sentinels."""

import hashlib
import importlib
import traceback
from dataclasses import replace
from datetime import timedelta, timezone
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from PIL import Image

from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterPermanentError, AdapterTransientError,
)
from content_engine.delivery.instagram.client import (
    ContainerStatus, InstagramClient, InstagramRequest, Operation,
    RecordingInstagramTransport, create_live_instagram_client,
)
from content_engine.delivery.instagram.config import InstagramConfig
from content_engine.delivery.instagram.errors import FailureOperation, InstagramFailure, map_failure
from content_engine.delivery.instagram.tokens import LongLivedToken, TokenRefreshPolicy
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.staging import (
    InMemoryMediaStaging, PinnedMedia, TransportMedia, create_jpeg_derivative,
    stage_ordered_media, validate_https_url,
)
from content_engine.models import CarouselRender, ContentItem, PublicationJob
from content_engine.services.publications import build_publication_package, create_publication_job
from tests.safe.test_content_publications import NOW, PublicationFixtureMixin


TOKEN = "synthetic-token-sentinel"
SECRET = "synthetic-secret-sentinel"


def config():
    return InstagramConfig(TOKEN, "12345", "v99.0", SECRET)


class NoNetworkMixin:
    def setUp(self):
        super().setUp()
        for target in ("socket.create_connection", "socket.getaddrinfo",
                       "socket.socket.connect", "socket.socket.connect_ex"):
            self.enterContext(patch(target, side_effect=AssertionError("Network forbidden")))


class InstagramFoundationTests(NoNetworkMixin, SimpleTestCase):
    def test_missing_configuration_is_lazy_and_never_breaks_settings(self):
        with patch.dict("os.environ", {}, clear=True):
            importlib.import_module("content_engine.delivery.instagram.config")
            from django.conf import settings
            self.assertEqual(settings.SETTINGS_MODULE, "config.settings_test")
            with self.assertRaisesRegex(AdapterConfigurationError, "INSTAGRAM_ACCESS_TOKEN"):
                InstagramConfig.from_environment()

    def test_each_required_setting_is_validated_without_echoing_values(self):
        env = {"INSTAGRAM_ACCESS_TOKEN": TOKEN, "INSTAGRAM_USER_ID": "12345",
               "INSTAGRAM_API_VERSION": "v99.0", "INSTAGRAM_APP_SECRET": SECRET}
        self.assertEqual(InstagramConfig.from_environment(env), config())
        for name in ("INSTAGRAM_ACCESS_TOKEN", "INSTAGRAM_USER_ID", "INSTAGRAM_API_VERSION"):
            with self.subTest(name=name), self.assertRaises(AdapterConfigurationError) as caught:
                InstagramConfig.from_environment({key: value for key, value in env.items() if key != name})
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertNotIn(SECRET, repr(caught.exception))
        for invalid in (replace(config(), user_id=TOKEN), replace(config(), api_version=SECRET)):
            with self.assertRaises(AdapterConfigurationError) as caught:
                InstagramClient(invalid, transport=RecordingInstagramTransport())
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertNotIn(SECRET, str(caught.exception))

    def test_live_factory_requires_explicit_timeout_and_optional_secret_is_not_required(self):
        replace(config(), app_secret=None).validate()
        with self.assertRaises(TypeError):
            create_live_instagram_client(config())
        self.assertIsInstance(create_live_instagram_client(config(), timeout_seconds=10), InstagramClient)

    def test_secrets_absent_from_repr_and_transport_exception_chain(self):
        token = LongLivedToken(TOKEN, NOW)
        for value in (config(), token, InstagramRequest(Operation.REFRESH, refresh_token=token),
                      InstagramRequest(Operation.IMAGE, media_url=f"https://media.invalid/{SECRET}")):
            for secret in (TOKEN, SECRET):
                self.assertNotIn(secret, repr(value))
                self.assertNotIn(secret, str(value))
        for exception in (OSError(f"{TOKEN}/{SECRET}"), RuntimeError(f"{TOKEN}/{SECRET}")):
            transport = Mock()
            transport.execute.side_effect = exception
            with self.assertRaises((AdapterTransientError, AdapterPermanentError)) as caught:
                InstagramClient(config(), transport=transport).get_account_profile()
            error = caught.exception
            output = "".join(traceback.format_exception(error)) + repr(vars(error))
            self.assertIsNone(error.__context__)
            self.assertIsNone(error.__cause__)
            self.assertNotIn(TOKEN, output)
            self.assertNotIn(SECRET, output)

    def test_all_container_statuses_and_unknown_status(self):
        for status in ContainerStatus:
            self.assertIs(ContainerStatus.parse(status.value), status)
        for value in ("unknown", TOKEN, None, {}):
            with self.assertRaises(AdapterPermanentError) as caught:
                ContainerStatus.parse(value)
            self.assertNotIn(TOKEN, repr(caught.exception))

    def test_graph_error_mapping_and_sanitized_diagnostics(self):
        failure = InstagramFailure.from_graph({"error": {
            "type": "OAuthException", "code": 190, "error_subcode": 463,
            "message": TOKEN, "access_token": TOKEN, "app_secret": SECRET,
        }}, http_status=401)
        self.assertEqual((failure.graph_type, failure.code, failure.error_subcode),
                         ("OAuthException", 190, 463))
        self.assertIsInstance(map_failure(failure), AdapterConfigurationError)
        for status in (408, 429, 500, 503):
            error = map_failure(replace(failure, http_status=status))
            self.assertIsInstance(error, AdapterTransientError)
            self.assertTrue(error.retryable)
        self.assertIsInstance(map_failure(replace(failure, http_status=403)), AdapterConfigurationError)
        self.assertIsInstance(map_failure(InstagramFailure(is_transient=True)), AdapterTransientError)
        self.assertIsInstance(map_failure(InstagramFailure(network_failure=True)), AdapterTransientError)
        polluted = InstagramFailure.from_graph({"error": {
            "type": TOKEN, "code": SECRET, "error_subcode": True, "is_transient": TOKEN,
        }})
        self.assertIsNone(polluted.graph_type)
        self.assertIsNone(polluted.code)
        self.assertFalse(polluted.is_transient)
        for value in (failure, polluted, map_failure(failure)):
            self.assertNotIn(TOKEN, repr(value))
            self.assertNotIn(SECRET, repr(value))

    def test_diagnostic_format_uses_only_bounded_typed_fields(self):
        failure = InstagramFailure(http_status=400, code=100, error_subcode=33,
                                   container_id="101")
        self.assertEqual(str(map_failure(failure)),
                         "Instagram publishing failed (classification=permanent, http_status=400, "
                         "code=100, subcode=33, is_transient=false, container_id=101).")
        refreshed = map_failure(replace(failure, operation=FailureOperation.TOKEN_REFRESH,
                                       is_transient=True))
        self.assertIn("Instagram token_refresh failed (classification=transient", str(refreshed))
        self.assertIn("is_transient=true", str(refreshed))
        for value in (TOKEN, True, -1, 2**31, 1.5, {}, None):
            with self.subTest(value=value):
                error = map_failure(InstagramFailure(http_status=value, code=value,
                                    error_subcode=value, container_id=value, operation=value,
                                    is_transient=TOKEN, graph_type=value))
                self.assertEqual(str(error), "Instagram publishing failed "
                                 "(classification=permanent, is_transient=false).")
        for identifier in ("1" * 64, "0"):
            self.assertIn(f"container_id={identifier}",
                          str(map_failure(replace(failure, container_id=identifier))))
        for identifier in ("1" * 65, "101\n", "١٠١", "https://invalid.test/?token=sentinel"):
            self.assertNotIn("container_id=", str(map_failure(replace(failure, container_id=identifier))))
        bounded = map_failure(InstagramFailure(http_status=0, code=2**31 - 1, error_subcode=0))
        self.assertIn("http_status=0, code=2147483647, subcode=0", str(bounded))

    def test_all_client_operations_are_offline_and_carousel_order_is_preserved(self):
        token = LongLivedToken(TOKEN, NOW)
        transport = RecordingInstagramTransport(refresh_result=token)
        client = InstagramClient(config(), transport=transport)
        self.assertEqual(client.get_account_profile().username, "offline")
        image = client.create_image_container(image_url="https://media.invalid/one.jpg", is_carousel_item=True)
        video = client.create_video_container(video_url="https://media.invalid/two.mp4", is_carousel_item=True)
        carousel = client.create_carousel_container(children=(image, video), caption="exact caption")
        self.assertEqual(carousel, client.create_carousel_container(children=(image, video), caption="exact caption"))
        self.assertNotEqual(carousel, client.create_carousel_container(children=(video, image), caption="exact caption"))
        self.assertIs(client.get_container_status(carousel), ContainerStatus.FINISHED)
        self.assertTrue(client.publish_container(carousel).id.startswith("offline:"))
        policy = TokenRefreshPolicy(timedelta(0), timedelta(days=1))
        self.assertIs(client.refresh_long_lived_token(token, policy=policy, now=NOW), token)
        self.assertEqual(set(transport.operations), set(Operation))
        self.assertNotIn(TOKEN, repr(transport))
        with self.assertRaises(AdapterCapabilityError):
            client.create_carousel_container(children=(image,))

    def test_refresh_eligibility_expiration_and_unknown_expiry(self):
        policy = TokenRefreshPolicy(timedelta(days=1), timedelta(days=5))
        token = LongLivedToken(TOKEN, NOW, NOW + timedelta(days=60))
        self.assertFalse(policy.eligible(token, now=NOW))
        self.assertTrue(policy.eligible(token, now=NOW + timedelta(days=1)))
        self.assertFalse(policy.due(token, now=NOW + timedelta(days=54)))
        self.assertTrue(policy.due(token, now=NOW + timedelta(days=55)))
        self.assertFalse(policy.eligible(token, now=token.expires_at))
        unknown = replace(token, expires_at=None)
        self.assertTrue(policy.eligible(unknown, now=NOW + timedelta(days=1)))
        self.assertFalse(policy.due(unknown, now=NOW + timedelta(days=100)))
        with self.assertRaises(AdapterConfigurationError):
            policy.eligible(token, now=NOW.replace(tzinfo=None))

    def test_refresh_failure_is_distinct_from_publishing_failure(self):
        transport = RecordingInstagramTransport(failure=InstagramFailure(http_status=503))
        client = InstagramClient(config(), transport=transport)
        with self.assertRaises(AdapterTransientError) as publish:
            client.get_account_profile()
        with self.assertRaises(AdapterTransientError) as refresh:
            client.refresh_long_lived_token(LongLivedToken(TOKEN, NOW),
                                           policy=TokenRefreshPolicy(timedelta(0), timedelta(days=1)), now=NOW)
        self.assertIs(publish.exception.failure.operation, FailureOperation.PUBLISHING)
        self.assertIs(refresh.exception.failure.operation, FailureOperation.TOKEN_REFRESH)
        with self.assertRaises(AdapterConfigurationError) as early:
            client.refresh_long_lived_token(LongLivedToken(TOKEN, NOW),
                                           policy=TokenRefreshPolicy(timedelta(days=1), timedelta(days=1)), now=NOW)
        self.assertIs(early.exception.failure.operation, FailureOperation.TOKEN_REFRESH)

    def test_typed_request_preserves_exact_refresh_token_and_carousel_children(self):
        token = LongLivedToken(TOKEN, NOW)
        transport = Mock(wraps=RecordingInstagramTransport(refresh_result=token))
        client = InstagramClient(config(), transport=transport)
        client.refresh_long_lived_token(
            token, policy=TokenRefreshPolicy(timedelta(0), timedelta(days=1)), now=NOW
        )
        self.assertIs(transport.execute.call_args.args[0].refresh_token, token)
        first = client.create_image_container(image_url="https://media.invalid/z.jpg", is_carousel_item=True)
        second = client.create_image_container(image_url="https://media.invalid/a.jpg", is_carousel_item=True)
        client.create_carousel_container(children=(first, second), caption="exact")
        request = transport.execute.call_args.args[0]
        self.assertEqual(request.children, (first.id, second.id))
        self.assertEqual(request.caption, "exact")

    def test_malformed_transport_result_and_naive_refresh_time_fail_closed(self):
        client = InstagramClient(config(), transport=Mock(execute=Mock(return_value={"token": TOKEN})))
        with self.assertRaises(AdapterPermanentError) as caught:
            client.get_account_profile()
        self.assertNotIn(TOKEN, repr(vars(caught.exception)))
        with self.assertRaises(AdapterConfigurationError) as refresh:
            client.refresh_long_lived_token(
                LongLivedToken(TOKEN, NOW),
                policy=TokenRefreshPolicy(timedelta(0), timedelta(days=1)),
                now=NOW.replace(tzinfo=None),
            )
        self.assertIs(refresh.exception.failure.operation, FailureOperation.TOKEN_REFRESH)


class MediaStagingTests(NoNetworkMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        output = BytesIO()
        Image.new("RGBA", (12, 8), (255, 0, 0, 0)).save(output, format="PNG")
        self.master = output.getvalue()
        self.pin = PinnedMedia("a" * 64, "artifacts/content/graphics/z.png",
                               hashlib.sha256(self.master).hexdigest(), "image/png")
        self.media = TransportMedia(self.pin, self.master, "image/png")
        self.staging = InMemoryMediaStaging()
        self.ttl = timedelta(hours=1)

    def test_https_validation_rejects_unsafe_urls_without_echo(self):
        validate_https_url("https://media.example.test/image.jpg?signature=synthetic")
        for url in ("http://media.test/a", "file:///a", "https:///a", "https://localhost/a",
                    "https://127.0.0.1/a", "https://10.0.0.1/a", "https://[::1]/a",
                    f"https://{TOKEN}:{SECRET}@media.test/a", "https://media.test:bad/a",
                    "https://media.test/a\n", "https://media.test/a#fragment"):
            with self.subTest(url=url), self.assertRaises(AdapterConfigurationError) as caught:
                validate_https_url(url)
            self.assertNotIn(TOKEN, repr(caught.exception))
            self.assertNotIn(SECRET, repr(caught.exception))

    def test_identity_source_binding_and_explicit_lease(self):
        first = self.staging.stage(self.media, now=NOW, ttl=self.ttl)
        self.assertEqual(first, self.staging.stage(self.media, now=NOW, ttl=self.ttl))
        self.assertEqual(first.source, self.pin)
        self.assertEqual(first.transport_sha256, self.pin.sha256)
        self.assertEqual(first.expires_at, NOW + self.ttl)
        equivalent = self.staging.stage(
            self.media, now=NOW.astimezone(timezone(timedelta(hours=3))), ttl=self.ttl
        )
        self.assertEqual(first.identity, equivalent.identity)
        self.assertNotIn(first.url, repr(first))
        later = self.staging.stage(self.media, now=NOW + self.ttl, ttl=self.ttl)
        self.assertEqual(first.transport_identity, later.transport_identity)
        self.assertNotEqual(first.identity, later.identity)
        other = replace(self.media, source=replace(self.pin, artifact_fingerprint="b" * 64))
        self.assertNotEqual(self.media.identity, other.identity)
        with self.assertRaises(AdapterPermanentError):
            replace(self.media, content=b"changed master")

    def test_expiry_cleanup_and_revoke_are_enforced(self):
        staged = self.staging.stage(self.media, now=NOW, ttl=self.ttl)
        self.assertEqual(self.staging.read(staged.identity, now=NOW), self.master)
        self.assertFalse(staged.expired(now=staged.expires_at - timedelta(microseconds=1)))
        self.assertTrue(staged.expired(now=staged.expires_at))
        with self.assertRaises(AdapterPermanentError):
            self.staging.read(staged.identity, now=staged.expires_at)
        self.assertEqual(self.staging.cleanup(now=staged.expires_at), 1)
        self.assertEqual(self.staging.cleanup(now=staged.expires_at), 0)
        self.staging.revoke(staged.identity)
        with self.assertRaises(AdapterPermanentError):
            self.staging.stage(self.media, now=NOW, ttl=self.ttl)
        later = self.staging.stage(self.media, now=NOW + self.ttl, ttl=self.ttl)
        self.staging.revoke(later.identity)
        with self.assertRaises(AdapterPermanentError):
            self.staging.read(later.identity, now=NOW + self.ttl)

    def test_invalid_ttl_and_naive_time(self):
        for ttl in (timedelta(0), -self.ttl):
            with self.assertRaises(AdapterConfigurationError):
                self.staging.stage(self.media, now=NOW, ttl=ttl)
        with self.assertRaises(AdapterConfigurationError):
            self.staging.stage(self.media, now=NOW.replace(tzinfo=None), ttl=self.ttl)

    def test_png_to_jpeg_is_deterministic_and_master_is_unchanged(self):
        derivative = create_jpeg_derivative(self.pin, self.master)
        self.assertEqual(derivative, create_jpeg_derivative(self.pin, self.master))
        self.assertEqual(derivative.source, self.pin)
        self.assertNotEqual(derivative.sha256, self.pin.sha256)
        self.assertNotEqual(derivative.identity, self.media.identity)
        self.assertNotEqual(derivative.identity, replace(derivative, encoder="future-encoder").identity)
        self.assertEqual(derivative.conversion.quality, 90)
        self.assertEqual(derivative.conversion.metadata, "strip")
        self.assertIn("libjpeg/", derivative.encoder)
        self.pin.verify(self.master)
        with Image.open(BytesIO(derivative.content)) as image:
            self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", (12, 8)))
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        staged = self.staging.stage(derivative, now=NOW, ttl=self.ttl)
        self.assertEqual(staged.transport_sha256, derivative.sha256)
        self.assertEqual(self.staging.read(staged.identity, now=NOW), derivative.content)
        with self.assertRaises(AdapterPermanentError):
            create_jpeg_derivative(self.pin, b"modified")

    def test_staging_carousel_keeps_input_order(self):
        second = replace(self.media, source=replace(self.pin, artifact_path="artifacts/content/graphics/a.png"))
        staged = stage_ordered_media(self.staging, (self.media, second), now=NOW, ttl=self.ttl)
        self.assertEqual(tuple(item.source for item in staged), (self.pin, second.source))


class PinnedMediaBridgeTests(NoNetworkMixin, PublicationFixtureMixin, TestCase):
    def test_image_pin_keeps_selected_master_when_a_newer_graphic_exists(self):
        item = self.create_content(ContentItem.ContentType.PREDICTION_OF_DAY, "live001a-image")
        render = self.create_graphic(item, "live001a-image")
        job = create_publication_job(content_item=item, artifact=render,
                                     destination=PublicationJob.Destination.INSTAGRAM,
                                     placement=PublicationJob.Placement.FEED)
        package = build_publication_package(self.approve(job))
        self.create_graphic(item, "live001a-newer", sha256="b" * 64)
        pin, = resolve_pinned_media(package)
        self.assertEqual((pin.artifact_path, pin.sha256, pin.media_type),
                         (render.artifact_path, render.sha256, "image/png"))

    def test_video_pin_uses_cp001_hash_and_rejects_changed_package_or_artifact(self):
        _, render, job = self.create_video_job("live001a")
        package = build_publication_package(self.approve(job))
        pin, = resolve_pinned_media(package)
        self.assertEqual((pin.artifact_path, pin.sha256, pin.media_type),
                         (render.artifact_path, render.artifact_sha256, "video/mp4"))
        with self.assertRaises(AdapterPermanentError):
            resolve_pinned_media(replace(package, caption="unapproved"))
        type(render).objects.filter(pk=render.pk).update(artifact_sha256="b" * 64)
        with self.assertRaises(ValidationError):
            resolve_pinned_media(package)

    def test_carousel_pins_follow_cp001_persisted_order(self):
        item = self.create_content(ContentItem.ContentType.WEEKEND_RADAR, "live001a-carousel")
        render = self.create_carousel(item, "live001a-carousel", carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR)
        job = create_publication_job(content_item=item, artifact=render,
                                     destination=PublicationJob.Destination.INSTAGRAM,
                                     placement=PublicationJob.Placement.CAROUSEL)
        package = build_publication_package(self.approve(job))
        pins = resolve_pinned_media(package)
        self.assertEqual(tuple(pin.artifact_path for pin in pins), package.artifact_paths)
        self.assertEqual(tuple(pin.sha256 for pin in pins), tuple(f"{i + 1:02x}" * 32 for i in range(5)))
        self.assertTrue(all(pin.artifact_fingerprint == job.artifact_fingerprint for pin in pins))

"""FB-001B: synthetic credentials, in-memory staging, isolated SQLite, no network."""

import hashlib
import traceback
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase
from PIL import Image

from content_engine.delivery.adapters import PlatformAdapter
from content_engine.delivery.artifacts import LocalArtifactReader
from content_engine.delivery.errors import (
    AdapterCapabilityError, AdapterConfigurationError, AdapterPermanentError,
    AdapterTransientError, AdapterUncertainError,
)
from content_engine.delivery.facebook.adapter import FacebookPlatformAdapter
from content_engine.delivery.facebook.client import FacebookClient, RecordingFacebookTransport
from content_engine.delivery.facebook.errors import FacebookFailure, Operation, map_failure
from content_engine.delivery.pinned_media import resolve_pinned_media
from content_engine.delivery.staging import InMemoryMediaStaging, PinnedMedia, create_jpeg_derivative
from content_engine.delivery.worker import DELIVERY_LEASE_DURATION
from content_engine.models import ContentItem, PublicationJob
from content_engine.services.publications import (
    PublicationPackage, build_publication_package, create_publication_job, schedule_publication_job,
)
from tests.safe.test_content_publications import PublicationFixtureMixin
from tests.safe.test_facebook_foundation import IMAGE, SECRET, TOKEN, config


NOW = datetime(2026, 9, 6, tzinfo=timezone.utc)


class TrackingStaging(InMemoryMediaStaging):
    def __init__(self):
        super().__init__()
        self.media = []
        self.leases = []
        self.revocations = []
        self.fail_revoke = False

    def stage(self, media, *, now, ttl):
        lease = replace(super().stage(media, now=now, ttl=ttl), url=IMAGE)
        self.media.append(media)
        self.leases.append(lease)
        return lease

    def revoke(self, identity):
        self.revocations.append(identity)
        if self.fail_revoke:
            raise RuntimeError(TOKEN + IMAGE + SECRET)
        super().revoke(identity)


class FacebookAdapterTests(SimpleTestCase):
    def setUp(self):
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                       "socket.socket.connect_ex", "socket.socket.sendto"):
            self.enterContext(patch(target, side_effect=AssertionError("Network forbidden")))
        output = BytesIO()
        Image.new("RGBA", (12, 8), (255, 0, 0, 0)).save(output, format="PNG")
        self.master = output.getvalue()
        self.pin = PinnedMedia("a" * 64, "artifacts/content/graphics/exact.png",
                               hashlib.sha256(self.master).hexdigest(), "image/png")
        self.package = PublicationPackage(1, 2, PublicationJob.Destination.FACEBOOK,
            PublicationJob.Placement.FEED, PublicationJob.MediaKind.SINGLE_IMAGE,
            (self.pin.artifact_path,), None, "  Точный caption\n& #tag 🙂  ", NOW, "persisted-key", title="", visibility="")
        self.staging = TrackingStaging()
        self.transport = RecordingFacebookTransport()
        self.client = Mock(wraps=FacebookClient(config(), transport=self.transport))
        self.resolver = Mock(return_value=(self.pin,))
        self.reader = Mock(return_value=self.master)

    def adapter(self, **overrides):
        options = dict(client=self.client, staging=self.staging, resolver=self.resolver,
                       reader=self.reader, clock=lambda: NOW, monotonic=lambda: 0,
                       staging_ttl=DELIVERY_LEASE_DURATION * 2,
                       delivery_timeout_seconds=DELIVERY_LEASE_DURATION.total_seconds() / 2)
        options.update(overrides)
        return FacebookPlatformAdapter(**options)

    def assert_sanitized(self, error):
        output = "".join(traceback.format_exception(error)) + repr(vars(error))
        for value in (TOKEN, IMAGE, SECRET):
            self.assertNotIn(value, output)
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def test_construction_is_lazy_and_capabilities_are_exact(self):
        adapter = self.adapter()
        self.assertIsInstance(adapter, PlatformAdapter)
        capabilities = adapter.capabilities()
        self.assertEqual(capabilities.destination, PublicationJob.Destination.FACEBOOK)
        self.assertEqual(capabilities.supported_placements, {PublicationJob.Placement.FEED})
        self.assertEqual(capabilities.supported_media_kinds, {PublicationJob.MediaKind.SINGLE_IMAGE})
        self.resolver.assert_not_called()
        self.reader.assert_not_called()
        self.client.publish_image.assert_not_called()
        self.assertEqual(self.transport.operations, ())
        self.assertEqual(self.staging.media, [])

    def test_default_resolver_is_existing_authoritative_bridge(self):
        self.assertIs(FacebookPlatformAdapter.__init__.__kwdefaults__["resolver"], resolve_pinned_media)

    def test_success_preserves_caption_id_and_cleans_only_after_confirmation(self):
        def publish(**kwargs):
            self.assertEqual(self.staging.revocations, [])
            return FacebookClient(config(), transport=self.transport).publish_image(**kwargs)
        self.client.publish_image.side_effect = publish
        result = self.adapter().publish(self.package)
        expected = FacebookClient(config(), transport=RecordingFacebookTransport()).publish_image(
            image_url=IMAGE, caption=self.package.caption)
        self.assertTrue(result.success)
        self.assertEqual(result.destination, PublicationJob.Destination.FACEBOOK)
        self.assertEqual(result.external_publication_id, expected.id)
        self.assertIsNone(result.external_url)
        self.assertFalse(result.retryable)
        self.assertEqual(result.provider_status, "published")
        self.assertEqual(dict(result.metadata), {"staging_cleanup": "complete"})
        self.client.publish_image.assert_called_once_with(image_url=IMAGE, caption=self.package.caption)
        self.resolver.assert_called_once_with(self.package)
        self.reader.assert_called_once_with(self.pin)
        self.assertEqual(self.transport.operations, (Operation.PUBLISH_IMAGE,))
        self.assertEqual(self.staging.revocations, [self.staging.leases[0].identity])
        with self.assertRaises(AdapterPermanentError):
            self.staging.read(self.staging.leases[0].identity, now=NOW)

    def test_unsupported_packages_rejected_before_dependencies(self):
        packages = [object(), replace(self.package, destination=PublicationJob.Destination.INSTAGRAM)]
        packages += [replace(self.package, media_kind=kind) for kind in ("carousel", "video", "text")]
        packages += [replace(self.package, placement=kind) for kind in ("reel", "carousel", "story", "video")]
        for package in packages:
            with self.subTest(package=package), self.assertRaises(AdapterCapabilityError):
                self.adapter().publish(package)
        self.resolver.assert_not_called()
        self.assertEqual(self.staging.media, [])
        self.client.publish_image.assert_not_called()

    def test_exact_path_and_single_pin_required(self):
        for pins in ((), (self.pin, self.pin),
                     (replace(self.pin, artifact_path="artifacts/content/graphics/similar.png"),)):
            with self.subTest(pins=pins), self.assertRaises(AdapterCapabilityError):
                self.adapter(resolver=lambda package: pins).publish(self.package)
        self.reader.assert_not_called()
        self.assertEqual(self.staging.media, [])

    def test_video_pin_rejected(self):
        with self.assertRaises(AdapterCapabilityError):
            self.adapter(resolver=lambda package: (replace(self.pin, media_type="video/mp4"),)).publish(self.package)
        self.reader.assert_not_called()

    def test_sha_verified_even_with_injected_reader(self):
        for options in (dict(reader=lambda pin: b"changed"),
                        dict(resolver=lambda package: (replace(self.pin, sha256="b" * 64),))):
            with self.subTest(options=options), self.assertRaises(AdapterPermanentError):
                self.adapter(**options).publish(self.package)
        self.assertEqual(self.staging.media, [])
        self.client.publish_image.assert_not_called()

    def test_local_reader_exact_file_missing_and_modified_no_discovery(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / self.pin.artifact_path
            path.parent.mkdir(parents=True)
            path.with_name("similar.png").write_bytes(self.master)
            adapter = self.adapter(reader=LocalArtifactReader(root))
            with self.assertRaises(AdapterPermanentError):
                adapter.publish(self.package)
            path.write_bytes(b"changed")
            with self.assertRaises(AdapterPermanentError):
                adapter.publish(self.package)
            path.write_bytes(self.master)
            before = sorted(root.rglob("*"))
            self.assertTrue(adapter.publish(self.package).success)
            self.assertEqual(path.read_bytes(), self.master)
            self.assertEqual(sorted(root.rglob("*")), before)

    def test_png_uses_exact_governed_derivative_and_transport_identity(self):
        with patch("content_engine.delivery.facebook.adapter.create_jpeg_derivative",
                   wraps=create_jpeg_derivative) as convert:
            self.adapter().publish(self.package)
        convert.assert_called_once_with(self.pin, self.master)
        expected = create_jpeg_derivative(self.pin, self.master)
        media, lease = self.staging.media[0], self.staging.leases[0]
        self.assertEqual(media, expected)
        self.assertEqual((lease.source, lease.transport_identity, lease.transport_sha256, lease.media_type),
                         (self.pin, expected.identity, expected.sha256, "image/jpeg"))
        self.pin.verify(self.master)

    def test_jpeg_exact_bytes_without_conversion(self):
        master = create_jpeg_derivative(self.pin, self.master).content
        pin = replace(self.pin, artifact_path="artifacts/content/graphics/exact.jpg",
                      sha256=hashlib.sha256(master).hexdigest(), media_type="image/jpeg")
        with patch("content_engine.delivery.facebook.adapter.create_jpeg_derivative") as convert:
            self.adapter(resolver=lambda package: (pin,), reader=lambda pin: master).publish(
                replace(self.package, artifact_paths=(pin.artifact_path,)))
        convert.assert_not_called()
        media = self.staging.media[0]
        self.assertEqual(media.content, master)
        self.assertEqual(media.sha256, pin.sha256)
        self.assertIsNone(media.conversion)

    def test_success_survives_cleanup_failure(self):
        self.staging.fail_revoke = True
        result = self.adapter().publish(self.package)
        self.assertTrue(result.success)
        self.assertEqual(result.metadata["staging_cleanup"], "deferred")
        for secret in (IMAGE, TOKEN, SECRET):
            self.assertNotIn(secret, repr(result))

    def test_typed_failures_preserve_diagnostics_and_conservative_cleanup(self):
        cases = [(FacebookFailure(http_status=400, code=100), AdapterPermanentError, True),
                 (FacebookFailure(http_status=403, code=200), AdapterConfigurationError, True),
                 (FacebookFailure(http_status=429, code=4), AdapterTransientError, False),
                 (FacebookFailure(network_failure=True, request_started=False), AdapterTransientError, False),
                 (FacebookFailure(ambiguous_publish=True), AdapterUncertainError, False)]
        for failure, kind, revoke in cases:
            with self.subTest(kind=kind, failure=failure):
                staging = TrackingStaging()
                transport = RecordingFacebookTransport(failure=failure)
                client = FacebookClient(config(), transport=transport)
                with self.assertRaises(kind) as caught:
                    self.adapter(staging=staging, client=client).publish(self.package)
                self.assert_sanitized(caught.exception)
                self.assertEqual(caught.exception.failure.code, failure.code)
                self.assertEqual(caught.exception.failure.operation, Operation.PUBLISH_IMAGE)
                self.assertEqual(bool(staging.revocations), revoke)
                self.assertEqual(transport.operations, (Operation.PUBLISH_IMAGE,))
                if not revoke:
                    self.assertEqual(staging.read(staging.leases[0].identity, now=NOW), staging.media[0].content)
                if kind is AdapterUncertainError:
                    self.assertFalse(caught.exception.retryable)

    def test_unknown_or_untrusted_publish_errors_are_uncertain_without_cleanup(self):
        for kind in (RuntimeError, AdapterPermanentError, AdapterConfigurationError, AdapterTransientError):
            self.client.publish_image.side_effect = kind(IMAGE + TOKEN + SECRET)
            with self.subTest(kind=kind), self.assertRaises(AdapterUncertainError) as caught:
                self.adapter().publish(self.package)
            self.assert_sanitized(caught.exception)
            self.assertFalse(caught.exception.retryable)
        self.assertEqual(self.staging.revocations, [])

    def test_invalid_publish_result_is_uncertain(self):
        for result in (None, {"id": "456", "body": SECRET}, Mock(id=TOKEN)):
            self.client.publish_image.return_value = result
            with self.subTest(result=result), self.assertRaises(AdapterUncertainError) as caught:
                self.adapter().publish(self.package)
            self.assert_sanitized(caught.exception)
        self.assertEqual(self.staging.revocations, [])

    def test_preparation_errors_preserve_taxonomy_without_raw_chain(self):
        for kind in (RuntimeError, AdapterPermanentError, AdapterConfigurationError,
                     AdapterCapabilityError, AdapterTransientError, AdapterUncertainError):
            expected = AdapterPermanentError if kind is RuntimeError else kind
            for seam in ("reader", "resolver", "staging"):
                dependency = Mock(side_effect=kind(TOKEN + IMAGE + SECRET))
                options = {seam: Mock(stage=dependency) if seam == "staging" else dependency}
                with self.subTest(kind=kind, seam=seam), self.assertRaises(expected) as caught:
                    self.adapter(**options).publish(self.package)
                self.assert_sanitized(caught.exception)
        self.client.publish_image.assert_not_called()

    def test_typed_provider_failure_is_remapped_without_polluted_context(self):
        def publish(**kwargs):
            try:
                raise RuntimeError(TOKEN + SECRET + IMAGE)
            except RuntimeError:
                raise map_failure(FacebookFailure(operation=Operation.PUBLISH_IMAGE, http_status=400, code=100))
        self.client.publish_image.side_effect = publish
        with self.assertRaises(AdapterPermanentError) as caught:
            self.adapter().publish(self.package)
        self.assert_sanitized(caught.exception)
        self.assertEqual(caught.exception.failure.code, 100)
        self.assertEqual(len(self.staging.revocations), 1)

    def test_budget_and_ttl_configuration(self):
        lease = DELIVERY_LEASE_DURATION.total_seconds()
        for budget in (True, None, "10", 0, -1, float("inf"), float("nan"), lease, lease + 1):
            with self.subTest(budget=budget), self.assertRaises(AdapterConfigurationError):
                self.adapter(delivery_timeout_seconds=budget)
        for ttl in (None, timedelta(0), timedelta(seconds=lease / 2)):
            with self.subTest(ttl=ttl), self.assertRaises(AdapterConfigurationError):
                self.adapter(staging_ttl=ttl)

    def test_deadline_checked_before_staging_and_before_publish(self):
        budget = DELIVERY_LEASE_DURATION.total_seconds() / 2
        with self.assertRaises(AdapterTransientError):
            self.adapter(monotonic=Mock(side_effect=[0, budget])).publish(self.package)
        self.assertEqual(self.staging.media, [])
        with self.assertRaises(AdapterTransientError):
            self.adapter(monotonic=Mock(side_effect=[0, 0, budget])).publish(self.package)
        self.assertEqual(len(self.staging.media), 1)
        self.assertEqual(self.staging.revocations, [])
        self.client.publish_image.assert_not_called()

    def test_staged_identity_type_hash_https_and_remaining_ttl_enforced(self):
        mutations = [dict(source=replace(self.pin, artifact_fingerprint="b" * 64)),
                     dict(transport_identity="wrong"), dict(transport_sha256="b" * 64),
                     dict(media_type="image/png"), dict(url="http://media.invalid/"),
                     dict(expires_at=NOW + DELIVERY_LEASE_DURATION / 2)]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                staging = TrackingStaging()
                original = staging.stage
                def stage(*args, **kwargs):
                    result = original(*args, **kwargs)
                    # Deliberately violate the frozen contract to model a broken dependency.
                    for key, value in mutation.items():
                        object.__setattr__(result, key, value)
                    return result
                staging.stage = stage
                with self.assertRaises(AdapterConfigurationError) as caught:
                    self.adapter(staging=staging).publish(self.package)
                self.assert_sanitized(caught.exception)
                self.assertEqual(staging.revocations, [staging.leases[0].identity])
        self.client.publish_image.assert_not_called()

    def test_shared_reader_preserves_instagram_public_import(self):
        from content_engine.delivery.instagram.adapter import LocalArtifactReader as LegacyReader
        self.assertIs(LegacyReader, LocalArtifactReader)


class FacebookPinnedPackageTests(PublicationFixtureMixin, TestCase):
    """Existing resolver exercised against isolated SQLite fixtures only."""

    def test_persisted_package_exact_pin_and_caption_newer_artifact_ignored(self):
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                       "socket.socket.connect_ex", "socket.socket.sendto"):
            self.enterContext(patch(target, side_effect=AssertionError("Network forbidden")))
        output = BytesIO()
        Image.new("RGB", (12, 8), "blue").save(output, format="PNG")
        master = output.getvalue()
        item = self.create_content(ContentItem.ContentType.PREDICTION_OF_DAY, "fb001b")
        graphic = self.create_graphic(item, "fb001b", sha256=hashlib.sha256(master).hexdigest())
        job = create_publication_job(content_item=item, artifact=graphic, destination="facebook", placement="feed")
        job = schedule_publication_job(self.approve(job), scheduled_for=NOW)
        package = build_publication_package(job)
        self.create_graphic(item, "fb001b-newer", sha256="b" * 64)
        reader = Mock(return_value=master)
        client = Mock(wraps=FacebookClient(config(), transport=RecordingFacebookTransport()))
        staging = TrackingStaging()
        adapter = FacebookPlatformAdapter(client=client, staging=staging, reader=reader,
            clock=lambda: NOW, monotonic=lambda: 0, staging_ttl=DELIVERY_LEASE_DURATION * 2,
            delivery_timeout_seconds=DELIVERY_LEASE_DURATION.total_seconds() / 2)
        for changed in (replace(package, caption="changed"),
                        replace(package, artifact_paths=("artifacts/content/graphics/other.png",))):
            with self.assertRaises(AdapterPermanentError):
                adapter.publish(changed)
        reader.assert_not_called()
        self.assertTrue(adapter.publish(package).success)
        pin = reader.call_args.args[0]
        self.assertEqual(pin.artifact_path, graphic.artifact_path)
        self.assertEqual(pin.sha256, graphic.sha256)
        self.assertEqual(pin.artifact_fingerprint, job.artifact_fingerprint)
        client.publish_image.assert_called_once_with(image_url=IMAGE, caption=job.caption_text)
        job.refresh_from_db()
        self.assertEqual(job.status, PublicationJob.Status.SCHEDULED)

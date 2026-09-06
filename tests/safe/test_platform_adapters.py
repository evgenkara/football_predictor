import socket
from dataclasses import FrozenInstanceError
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from content_engine.delivery import (
    AdapterCapabilities,
    AdapterCapabilityError,
    AdapterConfigurationError,
    AdapterDeliveryResult,
    AdapterError,
    AdapterPermanentError,
    AdapterTransientError,
    PlatformAdapterRegistry,
    RecordingPlatformAdapter,
    deliver_with_adapter,
    prepare_publication_delivery,
)
from content_engine.models import CarouselRender, ContentItem, PublicationJob
from content_engine.services.publications import (
    approve_publication_job,
    build_publication_package,
    cancel_publication_job,
    create_publication_job,
    schedule_publication_job,
    submit_publication_job_for_review,
)
from tests.safe.test_content_publications import NOW, PublicationFixtureMixin


class AdapterRegistryTests(SimpleTestCase):
    def create_adapter(self):
        return RecordingPlatformAdapter(
            destination=PublicationJob.Destination.INSTAGRAM,
            supported_placements={PublicationJob.Placement.FEED},
            supported_media_kinds={PublicationJob.MediaKind.SINGLE_IMAGE},
        )

    def test_registration_lookup_and_contains_return_exact_adapter(self):
        registry = PlatformAdapterRegistry()
        adapter = self.create_adapter()

        registry.register(adapter)

        self.assertTrue(registry.contains(PublicationJob.Destination.INSTAGRAM))
        self.assertIs(
            registry.get(PublicationJob.Destination.INSTAGRAM),
            adapter,
        )

    def test_duplicate_destination_registration_is_rejected(self):
        registry = PlatformAdapterRegistry()
        registry.register(self.create_adapter())

        with self.assertRaises(AdapterConfigurationError):
            registry.register(self.create_adapter())

    def test_unknown_destination_fails_closed(self):
        registry = PlatformAdapterRegistry()

        self.assertFalse(registry.contains(PublicationJob.Destination.FACEBOOK))
        with self.assertRaises(AdapterConfigurationError):
            registry.get(PublicationJob.Destination.FACEBOOK)

    def test_registry_instances_do_not_contaminate_each_other(self):
        first = PlatformAdapterRegistry()
        second = PlatformAdapterRegistry()
        first.register(self.create_adapter())

        self.assertTrue(first.contains(PublicationJob.Destination.INSTAGRAM))
        self.assertFalse(second.contains(PublicationJob.Destination.INSTAGRAM))


class AdapterErrorContractTests(SimpleTestCase):
    def test_error_taxonomy_has_explicit_retry_classification(self):
        expectations = (
            (AdapterConfigurationError, "configuration", False),
            (AdapterCapabilityError, "capability", False),
            (AdapterTransientError, "transient", True),
            (AdapterPermanentError, "permanent", False),
        )

        for error_type, classification, retryable in expectations:
            with self.subTest(error_type=error_type):
                error = error_type("typed failure")
                self.assertIsInstance(error, AdapterError)
                self.assertEqual(error.classification, classification)
                self.assertIs(error.retryable, retryable)


class PlatformAdapterTests(PublicationFixtureMixin, TestCase):
    scheduled_for = NOW + timedelta(hours=2)

    def schedule(self, job):
        job = submit_publication_job_for_review(job)
        job = approve_publication_job(job, approved_at=NOW)
        return schedule_publication_job(job, scheduled_for=self.scheduled_for)

    def create_scheduled_video_job(
        self,
        suffix="adapter-video",
        *,
        destination=PublicationJob.Destination.TIKTOK,
        placement=PublicationJob.Placement.VIDEO,
        caption="Exact approved video caption. #unchanged",
    ):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, suffix)
        video = self.create_video(item, suffix)
        job = create_publication_job(
            content_item=item,
            artifact=video,
            destination=destination,
            placement=placement,
            caption_text=caption,
            visibility="private" if destination == "youtube" else None,
        )
        return video, self.schedule(job)

    def create_scheduled_image_job(
        self,
        suffix="adapter-image",
        *,
        destination=PublicationJob.Destination.INSTAGRAM,
        placement=PublicationJob.Placement.FEED,
        caption="Exact approved image caption.",
    ):
        item = self.create_content(ContentItem.ContentType.PREDICTION_OF_DAY, suffix)
        graphic = self.create_graphic(item, suffix)
        job = create_publication_job(
            content_item=item,
            artifact=graphic,
            destination=destination,
            placement=placement,
            caption_text=caption,
            visibility="private" if destination == "youtube" else None,
        )
        return graphic, self.schedule(job)

    def create_scheduled_carousel_job(
        self,
        suffix="adapter-carousel",
        *,
        caption="Exact approved carousel caption.",
    ):
        item = self.create_content(ContentItem.ContentType.WEEKEND_RADAR, suffix)
        carousel = self.create_carousel(
            item,
            suffix,
            carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR,
        )
        job = create_publication_job(
            content_item=item,
            artifact=carousel,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.CAROUSEL,
            caption_text=caption,
        )
        return carousel, self.schedule(job)

    def create_registry(self, *adapters):
        registry = PlatformAdapterRegistry()
        for adapter in adapters:
            registry.register(adapter)
        return registry

    def instagram_adapter(self, *, placements=None, media_kinds=None):
        return RecordingPlatformAdapter(
            destination=PublicationJob.Destination.INSTAGRAM,
            supported_placements=placements
            or {
                PublicationJob.Placement.FEED,
                PublicationJob.Placement.CAROUSEL,
                PublicationJob.Placement.REEL,
            },
            supported_media_kinds=media_kinds
            or {
                PublicationJob.MediaKind.SINGLE_IMAGE,
                PublicationJob.MediaKind.CAROUSEL,
                PublicationJob.MediaKind.VIDEO,
            },
        )

    def test_capabilities_use_existing_enums_and_are_immutable(self):
        capabilities = self.instagram_adapter().capabilities()

        self.assertEqual(capabilities.destination, PublicationJob.Destination.INSTAGRAM)
        self.assertEqual(
            capabilities.supported_placements,
            frozenset(
                {
                    PublicationJob.Placement.FEED,
                    PublicationJob.Placement.CAROUSEL,
                    PublicationJob.Placement.REEL,
                }
            ),
        )
        with self.assertRaises(FrozenInstanceError):
            capabilities.destination = PublicationJob.Destination.FACEBOOK

        with self.assertRaises(AdapterConfigurationError):
            AdapterCapabilities(
                destination="threads",
                supported_placements={PublicationJob.Placement.FEED},
                supported_media_kinds={PublicationJob.MediaKind.SINGLE_IMAGE},
            )

    def test_supported_destination_placement_and_media_are_accepted(self):
        _, job = self.create_scheduled_image_job("supported")
        adapter = self.instagram_adapter()

        result = adapter.publish(build_publication_package(job))

        self.assertTrue(result.success)
        self.assertEqual(len(adapter.invocations), 1)

    def test_destination_mismatch_is_rejected_before_recording(self):
        _, job = self.create_scheduled_image_job(
            "destination-mismatch",
            destination=PublicationJob.Destination.FACEBOOK,
        )
        adapter = self.instagram_adapter()

        with self.assertRaises(AdapterCapabilityError):
            adapter.publish(build_publication_package(job))

        self.assertEqual(adapter.invocations, ())

    def test_placement_mismatch_is_rejected_before_recording(self):
        _, job = self.create_scheduled_image_job("placement-mismatch")
        adapter = self.instagram_adapter(
            placements={PublicationJob.Placement.REEL},
        )

        with self.assertRaises(AdapterCapabilityError):
            adapter.publish(build_publication_package(job))

        self.assertEqual(adapter.invocations, ())

    def test_media_kind_mismatch_is_rejected_before_recording(self):
        _, job = self.create_scheduled_image_job("media-mismatch")
        adapter = self.instagram_adapter(
            placements={PublicationJob.Placement.FEED},
            media_kinds={PublicationJob.MediaKind.VIDEO},
        )

        with self.assertRaises(AdapterCapabilityError):
            adapter.publish(build_publication_package(job))

        self.assertEqual(adapter.invocations, ())

    def test_real_video_image_and_carousel_packages_preserve_cp001_identity(self):
        video, video_job = self.create_scheduled_video_job("package-video")
        graphic, image_job = self.create_scheduled_image_job("package-image")
        carousel, carousel_job = self.create_scheduled_carousel_job("package-carousel")

        video_package = build_publication_package(video_job)
        image_package = build_publication_package(image_job)
        carousel_package = build_publication_package(carousel_job)

        self.assertEqual(video_package.artifact_paths, (video.artifact_path,))
        self.assertEqual(image_package.artifact_paths, (graphic.artifact_path,))
        self.assertEqual(
            carousel_package.artifact_paths,
            tuple(
                carousel.slides.order_by("position").values_list(
                    "artifact_path", flat=True
                )
            ),
        )
        self.assertEqual(carousel_package.manifest_path, carousel.manifest_path)
        for package, job in (
            (video_package, video_job),
            (image_package, image_job),
            (carousel_package, carousel_job),
        ):
            with self.subTest(media_kind=package.media_kind):
                self.assertEqual(package.publication_job_id, job.pk)
                self.assertEqual(package.destination, job.destination)
                self.assertEqual(package.placement, job.placement)
                self.assertEqual(package.caption, job.caption_text)
                self.assertEqual(package.scheduled_for, job.scheduled_for)
                self.assertEqual(package.idempotency_key, job.publication_key)

    def test_recording_adapter_records_exact_package_and_is_deterministic(self):
        _, job = self.create_scheduled_video_job("recording")
        package = build_publication_package(job)
        adapter = RecordingPlatformAdapter(
            destination=PublicationJob.Destination.TIKTOK,
            supported_placements={PublicationJob.Placement.VIDEO},
            supported_media_kinds={PublicationJob.MediaKind.VIDEO},
        )

        first = adapter.publish(package)
        second = adapter.publish(package)

        self.assertEqual(len(adapter.invocations), 2)
        self.assertIs(adapter.invocations[0], package)
        self.assertIs(adapter.invocations[1], package)
        self.assertEqual(first.external_publication_id, second.external_publication_id)
        self.assertEqual(first.metadata["idempotency_key"], package.idempotency_key)
        self.assertEqual(second.metadata["idempotency_key"], package.idempotency_key)
        self.assertTrue(first.success)
        self.assertFalse(first.retryable)

    def test_delivery_result_and_metadata_are_immutable(self):
        _, job = self.create_scheduled_video_job("immutable-result")
        package = build_publication_package(job)
        adapter = RecordingPlatformAdapter(
            destination=PublicationJob.Destination.TIKTOK,
            supported_placements={PublicationJob.Placement.VIDEO},
            supported_media_kinds={PublicationJob.MediaKind.VIDEO},
        )
        result = adapter.publish(package)

        self.assertIsInstance(result, AdapterDeliveryResult)
        with self.assertRaises(FrozenInstanceError):
            result.success = False
        with self.assertRaises(TypeError):
            result.metadata["changed"] = "yes"

    def test_prepare_and_deliver_require_scheduled_job(self):
        registry = self.create_registry(
            RecordingPlatformAdapter(
                destination=PublicationJob.Destination.TIKTOK,
                supported_placements={PublicationJob.Placement.VIDEO},
                supported_media_kinds={PublicationJob.MediaKind.VIDEO},
            )
        )

        _, _, draft = self.create_video_job("not-ready-draft")
        _, _, ready = self.create_video_job("not-ready-review")
        ready = submit_publication_job_for_review(ready)
        _, _, approved = self.create_video_job("not-ready-approved")
        approved = self.approve(approved)
        _, _, cancelled = self.create_video_job("not-ready-cancelled")
        cancelled = cancel_publication_job(cancelled)

        for job in (draft, ready, approved, cancelled):
            with self.subTest(status=job.status):
                with self.assertRaisesMessage(
                    ValidationError,
                    "Only scheduled publication jobs are delivery-ready",
                ):
                    prepare_publication_delivery(job, registry)

    def test_delivery_invocation_does_not_mutate_publication_job(self):
        _, job = self.create_scheduled_video_job("state-safety")
        adapter = RecordingPlatformAdapter(
            destination=PublicationJob.Destination.TIKTOK,
            supported_placements={PublicationJob.Placement.VIDEO},
            supported_media_kinds={PublicationJob.MediaKind.VIDEO},
        )
        registry = self.create_registry(adapter)
        before = (
            job.status,
            job.approved_at,
            job.scheduled_for,
            job.published_at,
        )

        result = deliver_with_adapter(job, registry)
        job.refresh_from_db()

        self.assertTrue(result.success)
        self.assertEqual(
            (
                job.status,
                job.approved_at,
                job.scheduled_for,
                job.published_at,
            ),
            before,
        )
        self.assertEqual(job.status, PublicationJob.Status.SCHEDULED)

    def test_current_governed_capability_examples_are_invocable(self):
        combinations = (
            (
                "instagram-feed",
                "image",
                PublicationJob.Destination.INSTAGRAM,
                PublicationJob.Placement.FEED,
            ),
            (
                "instagram-carousel",
                "carousel",
                PublicationJob.Destination.INSTAGRAM,
                PublicationJob.Placement.CAROUSEL,
            ),
            (
                "instagram-reel",
                "video",
                PublicationJob.Destination.INSTAGRAM,
                PublicationJob.Placement.REEL,
            ),
            (
                "facebook-feed",
                "image",
                PublicationJob.Destination.FACEBOOK,
                PublicationJob.Placement.FEED,
            ),
            (
                "facebook-reel",
                "video",
                PublicationJob.Destination.FACEBOOK,
                PublicationJob.Placement.REEL,
            ),
            (
                "tiktok-video",
                "video",
                PublicationJob.Destination.TIKTOK,
                PublicationJob.Placement.VIDEO,
            ),
            (
                "youtube-short",
                "video",
                PublicationJob.Destination.YOUTUBE,
                PublicationJob.Placement.SHORT,
            ),
        )

        for suffix, family, destination, placement in combinations:
            with self.subTest(destination=destination, placement=placement):
                if family == "video":
                    _, job = self.create_scheduled_video_job(
                        suffix,
                        destination=destination,
                        placement=placement,
                    )
                    media_kind = PublicationJob.MediaKind.VIDEO
                elif family == "image":
                    _, job = self.create_scheduled_image_job(
                        suffix,
                        destination=destination,
                        placement=placement,
                    )
                    media_kind = PublicationJob.MediaKind.SINGLE_IMAGE
                else:
                    _, job = self.create_scheduled_carousel_job(suffix)
                    media_kind = PublicationJob.MediaKind.CAROUSEL
                adapter = RecordingPlatformAdapter(
                    destination=destination,
                    supported_placements={placement},
                    supported_media_kinds={media_kind},
                )

                result = deliver_with_adapter(
                    job,
                    self.create_registry(adapter),
                )

                self.assertTrue(result.success)
                self.assertEqual(adapter.invocations[0].placement, placement)
                self.assertEqual(adapter.invocations[0].media_kind, media_kind)

    def test_preparation_and_all_media_delivery_make_zero_network_requests(self):
        _, video_job = self.create_scheduled_video_job(
            "offline-video",
            destination=PublicationJob.Destination.YOUTUBE,
            placement=PublicationJob.Placement.SHORT,
        )
        _, image_job = self.create_scheduled_image_job(
            "offline-image",
            destination=PublicationJob.Destination.FACEBOOK,
        )
        _, carousel_job = self.create_scheduled_carousel_job("offline-carousel")
        adapters = (
            RecordingPlatformAdapter(
                destination=PublicationJob.Destination.YOUTUBE,
                supported_placements={PublicationJob.Placement.SHORT},
                supported_media_kinds={PublicationJob.MediaKind.VIDEO},
            ),
            RecordingPlatformAdapter(
                destination=PublicationJob.Destination.FACEBOOK,
                supported_placements={PublicationJob.Placement.FEED},
                supported_media_kinds={PublicationJob.MediaKind.SINGLE_IMAGE},
            ),
            RecordingPlatformAdapter(
                destination=PublicationJob.Destination.INSTAGRAM,
                supported_placements={PublicationJob.Placement.CAROUSEL},
                supported_media_kinds={PublicationJob.MediaKind.CAROUSEL},
            ),
        )
        registry = self.create_registry(*adapters)

        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            for job in (video_job, image_job, carousel_job):
                prepared = prepare_publication_delivery(job, registry)
                self.assertEqual(prepared.publication_job_id, job.pk)
                deliver_with_adapter(job, registry)

        create_connection.assert_not_called()
        connect.assert_not_called()
        self.assertEqual([len(adapter.invocations) for adapter in adapters], [1, 1, 1])

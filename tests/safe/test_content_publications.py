import socket
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from content_engine.models import (
    CarouselRender,
    CarouselSlideRender,
    ContentItem,
    ContentRender,
    GraphicRender,
    PublicationJob,
)
from content_engine.services.publications import (
    approve_publication_job,
    build_publication_package,
    cancel_publication_job,
    create_publication_job,
    replace_publication_artifact,
    schedule_publication_job,
    submit_publication_job_for_review,
)


SHA_A = "a1" * 32
SHA_B = "b2" * 32
NOW = datetime(2026, 9, 3, 12, 0, tzinfo=timezone.utc)


class PublicationFixtureMixin:
    def create_content(self, content_type, suffix):
        return ContentItem.objects.create(
            content_key=f"publication-content:{suffix}",
            content_type=content_type,
            status=ContentItem.Status.RENDERED,
            title=f"{suffix} headline",
            hook=f"Watch {suffix}",
            structured_payload={
                "cta": {"text": "See the full match analysis in Magicscore."}
            },
        )

    def create_video(self, item, suffix):
        return ContentRender.objects.create(
            render_key=f"publication-video:{suffix}",
            content_item=item,
            status=ContentRender.Status.SUCCEEDED,
            renderer_name="magicscore_vertical",
            renderer_version="fc005c.v1",
            width=1080,
            height=1920,
            fps=30.0,
            duration_ms=30_000,
            artifact_path=f"artifacts/content/renders/{suffix}.mp4",
            artifact_sha256=SHA_A,
            finished_at=NOW,
        )

    def create_graphic(self, item, suffix, *, sha256=SHA_A):
        return GraphicRender.objects.create(
            render_key=f"publication-graphic:{suffix}",
            content_item=item,
            surface=GraphicRender.Surface.POST,
            artifact_path=f"artifacts/content/graphics/post/{suffix}.png",
            width=1080,
            height=1350,
            sha256=sha256,
            file_size_bytes=12_345,
            renderer_name="magicscore_graphic",
            renderer_version="gc005.v1",
        )

    def create_carousel(self, item, suffix, *, carousel_format):
        parent = CarouselRender.objects.create(
            render_key=f"publication-carousel:{suffix}",
            content_item=item,
            carousel_format=carousel_format,
            slide_count=5,
            manifest_path=(
                f"artifacts/content/graphics/carousels/{suffix}/manifest.json"
            ),
            manifest_sha256=SHA_A,
            manifest_file_size_bytes=2_048,
            renderer_name="magicscore_carousel",
            renderer_version="gc005.v1",
        )
        for position in range(5):
            CarouselSlideRender.objects.create(
                carousel_render=parent,
                position=position,
                role=CarouselSlideRender.Role.COVER,
                artifact_path=(
                    f"artifacts/content/graphics/carousels/{suffix}/"
                    f"{position:02d}-slide.png"
                ),
                width=1080,
                height=1350,
                sha256=f"{position + 1:02x}" * 32,
                file_size_bytes=10_000 + position,
            )
        return parent

    def create_video_job(self, suffix="job"):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, suffix)
        render = self.create_video(item, suffix)
        job = create_publication_job(
            content_item=item,
            artifact=render,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.REEL,
        )
        return item, render, job

    def approve(self, job):
        job = submit_publication_job_for_review(job)
        return approve_publication_job(job, approved_at=NOW)


class PublicationArtifactTypeTests(PublicationFixtureMixin, TestCase):
    def test_completed_video_render_can_be_queued_and_packaged(self):
        item, render, job = self.create_video_job("video")
        package = build_publication_package(self.approve(job))

        self.assertEqual(job.render_id, render.pk)
        self.assertEqual(package.content_item_id, item.pk)
        self.assertEqual(package.media_kind, PublicationJob.MediaKind.VIDEO)
        self.assertEqual(package.artifact_paths, (render.artifact_path,))

    def test_all_three_single_image_formats_can_be_queued(self):
        formats = (
            (ContentItem.ContentType.PREDICTION_OF_DAY, "prediction-card"),
            (ContentItem.ContentType.MATCH_PREVIEW, "match-preview"),
            (ContentItem.ContentType.STAT_BATTLE, "stat-battle"),
        )
        for content_type, suffix in formats:
            with self.subTest(content_type=content_type):
                item = self.create_content(content_type, suffix)
                graphic = self.create_graphic(item, suffix)
                job = create_publication_job(
                    content_item=item,
                    artifact=graphic,
                    destination=PublicationJob.Destination.INSTAGRAM,
                    placement=PublicationJob.Placement.FEED,
                )
                package = build_publication_package(self.approve(job))
                self.assertEqual(package.media_kind, PublicationJob.MediaKind.SINGLE_IMAGE)
                self.assertEqual(package.artifact_paths, (graphic.artifact_path,))

    def test_both_carousel_formats_preserve_slide_order(self):
        formats = (
            (
                ContentItem.ContentType.WEEKEND_RADAR,
                CarouselRender.CarouselFormat.WEEKEND_RADAR,
                "weekend-radar",
            ),
            (
                ContentItem.ContentType.ROUND_IN_60,
                CarouselRender.CarouselFormat.ROUND_IN_60,
                "round-results",
            ),
        )
        for content_type, carousel_format, suffix in formats:
            with self.subTest(content_type=content_type):
                item = self.create_content(content_type, suffix)
                carousel = self.create_carousel(
                    item, suffix, carousel_format=carousel_format
                )
                job = create_publication_job(
                    content_item=item,
                    artifact=carousel,
                    destination=PublicationJob.Destination.INSTAGRAM,
                    placement=PublicationJob.Placement.CAROUSEL,
                )
                package = build_publication_package(self.approve(job))
                expected = tuple(
                    carousel.slides.order_by("position").values_list(
                        "artifact_path", flat=True
                    )
                )
                self.assertEqual(package.artifact_paths, expected)
                self.assertEqual(package.manifest_path, carousel.manifest_path)


class PublicationPinningTests(PublicationFixtureMixin, TestCase):
    def test_exact_artifact_is_pinned_and_newer_render_does_not_replace_it(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "pinning")
        selected = self.create_graphic(item, "pinning-old")
        job = create_publication_job(
            content_item=item,
            artifact=selected,
            destination=PublicationJob.Destination.FACEBOOK,
            placement=PublicationJob.Placement.FEED,
        )
        newer = self.create_graphic(item, "pinning-new", sha256=SHA_B)
        package = build_publication_package(self.approve(job))

        self.assertEqual(job.graphic_render_id, selected.pk)
        self.assertNotEqual(job.graphic_render_id, newer.pk)
        self.assertEqual(package.artifact_paths, (selected.artifact_path,))

    def test_artifact_from_another_content_item_is_rejected(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "owner")
        other = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "other")
        graphic = self.create_graphic(other, "other")

        with self.assertRaises(ValidationError):
            create_publication_job(
                content_item=item,
                artifact=graphic,
                destination=PublicationJob.Destination.INSTAGRAM,
                placement=PublicationJob.Placement.FEED,
            )

    def test_preapproval_replacement_is_explicit_and_approved_replacement_fails(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "replace")
        first = self.create_graphic(item, "replace-first")
        second = self.create_graphic(item, "replace-second", sha256=SHA_B)
        job = create_publication_job(
            content_item=item,
            artifact=first,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.FEED,
        )
        job = replace_publication_artifact(job=job, content_item=item, artifact=second)
        self.assertEqual(job.graphic_render_id, second.pk)

        job = self.approve(job)
        with self.assertRaises(ValidationError):
            replace_publication_artifact(job=job, content_item=item, artifact=first)

    def test_artifact_metadata_change_after_approval_is_detected(self):
        _, render, job = self.create_video_job("changed")
        job = self.approve(job)
        ContentRender.objects.filter(pk=render.pk).update(artifact_sha256=SHA_B)

        with self.assertRaisesMessage(ValidationError, "changed after selection"):
            build_publication_package(job)


class PublicationLifecycleTests(PublicationFixtureMixin, TestCase):
    def test_valid_review_approval_schedule_lifecycle(self):
        _, _, job = self.create_video_job("lifecycle")
        self.assertEqual(job.status, PublicationJob.Status.DRAFT)
        job = submit_publication_job_for_review(job)
        self.assertEqual(job.status, PublicationJob.Status.READY_FOR_REVIEW)
        job = approve_publication_job(job, approved_at=NOW)
        self.assertEqual(job.status, PublicationJob.Status.APPROVED)
        self.assertEqual(job.approved_at, NOW)
        job = schedule_publication_job(job, scheduled_for=NOW + timedelta(hours=2))
        self.assertEqual(job.status, PublicationJob.Status.SCHEDULED)

    def test_invalid_transition_and_unapproved_publication_are_rejected(self):
        _, _, job = self.create_video_job("invalid-transition")
        with self.assertRaises(ValidationError):
            approve_publication_job(job, approved_at=NOW)
        with self.assertRaises(ValidationError):
            schedule_publication_job(job, scheduled_for=NOW + timedelta(hours=1))
        with self.assertRaises(ValidationError):
            build_publication_package(job)

    def test_cancellation_is_terminal_and_not_publishable(self):
        _, _, job = self.create_video_job("cancel")
        job = cancel_publication_job(job)
        self.assertEqual(job.status, PublicationJob.Status.CANCELLED)
        with self.assertRaises(ValidationError):
            submit_publication_job_for_review(job)
        with self.assertRaises(ValidationError):
            build_publication_package(job)

    def test_approved_identity_is_immutable(self):
        _, _, job = self.create_video_job("immutable")
        job = self.approve(job)
        job.caption_text = "Silent edit"
        with self.assertRaisesMessage(ValidationError, "identity is immutable"):
            job.save()


class PublicationDestinationTests(PublicationFixtureMixin, TestCase):
    def test_governed_destination_placement_media_combinations(self):
        combinations = (
            ("instagram-feed", "image", "instagram", "feed"),
            ("instagram-carousel", "carousel", "instagram", "carousel"),
            ("instagram-reel", "video", "instagram", "reel"),
            ("facebook-feed", "image", "facebook", "feed"),
            ("facebook-reel", "video", "facebook", "reel"),
            ("tiktok-video", "video", "tiktok", "video"),
            ("youtube-short", "video", "youtube", "short"),
        )
        for suffix, family, destination, placement in combinations:
            with self.subTest(destination=destination, placement=placement):
                if family == "video":
                    content_type = ContentItem.ContentType.MATCH_PREVIEW
                elif family == "image":
                    content_type = ContentItem.ContentType.PREDICTION_OF_DAY
                else:
                    content_type = ContentItem.ContentType.WEEKEND_RADAR
                item = self.create_content(content_type, suffix)
                if family == "video":
                    artifact = self.create_video(item, suffix)
                elif family == "image":
                    artifact = self.create_graphic(item, suffix)
                else:
                    artifact = self.create_carousel(
                        item,
                        suffix,
                        carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR,
                    )
                job = create_publication_job(
                    content_item=item,
                    artifact=artifact,
                    destination=destination,
                    placement=placement,
                    visibility="private" if destination == "youtube" else None,
                )
                self.assertEqual(job.destination, destination)
                self.assertEqual(job.placement, placement)

    def test_bad_media_combinations_fail_closed(self):
        combinations = (
            ("carousel-tiktok", "carousel", "tiktok", "video"),
            ("image-youtube", "image", "youtube", "short"),
            ("video-instagram-carousel", "video", "instagram", "carousel"),
        )
        for suffix, family, destination, placement in combinations:
            with self.subTest(suffix=suffix):
                content_type = (
                    ContentItem.ContentType.WEEKEND_RADAR
                    if family == "carousel"
                    else ContentItem.ContentType.MATCH_PREVIEW
                )
                item = self.create_content(content_type, suffix)
                if family == "carousel":
                    artifact = self.create_carousel(
                        item,
                        suffix,
                        carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR,
                    )
                elif family == "image":
                    artifact = self.create_graphic(item, suffix)
                else:
                    artifact = self.create_video(item, suffix)
                with self.assertRaises(ValidationError):
                    create_publication_job(
                        content_item=item,
                        artifact=artifact,
                        destination=destination,
                        placement=placement,
                        visibility="private" if destination == "youtube" else None,
                    )


class PublicationSchedulingAndIdempotencyTests(PublicationFixtureMixin, TestCase):
    def test_aware_schedule_and_reschedule_are_accepted(self):
        _, _, job = self.create_video_job("reschedule")
        job = self.approve(job)
        first = NOW + timedelta(hours=1)
        second = NOW + timedelta(hours=3)
        job = schedule_publication_job(job, scheduled_for=first)
        job = schedule_publication_job(job, scheduled_for=second)
        self.assertEqual(job.scheduled_for, second)

    def test_naive_schedule_is_rejected(self):
        _, _, job = self.create_video_job("naive")
        job = self.approve(job)
        with self.assertRaises(ValidationError):
            schedule_publication_job(job, scheduled_for=datetime(2026, 9, 3, 14, 0))

    def test_same_identity_is_idempotent_and_different_destination_is_allowed(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "idem")
        video = self.create_video(item, "idem")
        first = create_publication_job(
            content_item=item,
            artifact=video,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.REEL,
        )
        repeated = create_publication_job(
            content_item=item,
            artifact=video,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.REEL,
        )
        other = create_publication_job(
            content_item=item,
            artifact=video,
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
        )

        self.assertEqual(first.pk, repeated.pk)
        self.assertNotEqual(first.pk, other.pk)
        self.assertEqual(PublicationJob.objects.count(), 2)

    def test_services_and_package_build_make_no_network_requests(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "offline")
        video = self.create_video(item, "offline")
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            job = create_publication_job(
                content_item=item,
                artifact=video,
                destination=PublicationJob.Destination.YOUTUBE,
                placement=PublicationJob.Placement.SHORT,
                visibility="private",
            )
            job = submit_publication_job_for_review(job)
            job = approve_publication_job(job, approved_at=NOW)
            job = schedule_publication_job(job, scheduled_for=NOW + timedelta(hours=1))
            package = build_publication_package(job)

        create_connection.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(package.idempotency_key, job.publication_key)


class PublicationValidationTests(PublicationFixtureMixin, TestCase):
    def test_missing_content_item_is_rejected(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "missing-item")
        render = self.create_video(item, "missing-item")
        with self.assertRaises(ValidationError):
            create_publication_job(
                content_item=None,
                artifact=render,
                destination=PublicationJob.Destination.TIKTOK,
                placement=PublicationJob.Placement.VIDEO,
            )

    def test_incomplete_video_is_rejected(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "incomplete")
        render = ContentRender.objects.create(
            render_key="publication-video:incomplete",
            content_item=item,
            status=ContentRender.Status.SUCCEEDED,
        )
        with self.assertRaisesMessage(ValidationError, "persistence is incomplete"):
            create_publication_job(
                content_item=item,
                artifact=render,
                destination=PublicationJob.Destination.TIKTOK,
                placement=PublicationJob.Placement.VIDEO,
            )

    def test_unsafe_persisted_artifact_path_is_rejected(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "unsafe")
        render = self.create_video(item, "unsafe")
        ContentRender.objects.filter(pk=render.pk).update(artifact_path="../unsafe.mp4")
        render.refresh_from_db()
        with self.assertRaises(ValidationError):
            create_publication_job(
                content_item=item,
                artifact=render,
                destination=PublicationJob.Destination.TIKTOK,
                placement=PublicationJob.Placement.VIDEO,
            )

    def test_carousel_missing_slide_is_rejected(self):
        item = self.create_content(ContentItem.ContentType.WEEKEND_RADAR, "missing-slide")
        carousel = self.create_carousel(
            item,
            "missing-slide",
            carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR,
        )
        carousel.slides.order_by("position").last().delete()
        with self.assertRaisesMessage(ValidationError, "slide count"):
            create_publication_job(
                content_item=item,
                artifact=carousel,
                destination=PublicationJob.Destination.INSTAGRAM,
                placement=PublicationJob.Placement.CAROUSEL,
            )

    def test_carousel_gapped_positions_are_rejected(self):
        item = self.create_content(ContentItem.ContentType.WEEKEND_RADAR, "slide-gap")
        carousel = self.create_carousel(
            item,
            "slide-gap",
            carousel_format=CarouselRender.CarouselFormat.WEEKEND_RADAR,
        )
        final_slide = carousel.slides.get(position=4)
        CarouselSlideRender.objects.filter(pk=final_slide.pk).update(position=5)
        with self.assertRaisesMessage(ValidationError, "unique and complete"):
            create_publication_job(
                content_item=item,
                artifact=carousel,
                destination=PublicationJob.Destination.INSTAGRAM,
                placement=PublicationJob.Placement.CAROUSEL,
            )

    def test_caption_is_deterministic_and_explicit_caption_is_supported(self):
        item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "caption")
        video = self.create_video(item, "caption")
        job = create_publication_job(
            content_item=item,
            artifact=video,
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
        )
        self.assertEqual(
            job.caption_text,
            "Watch caption\n\nSee the full match analysis in Magicscore.",
        )

        other_item = self.create_content(ContentItem.ContentType.MATCH_PREVIEW, "explicit")
        other_video = self.create_video(other_item, "explicit")
        other_job = create_publication_job(
            content_item=other_item,
            artifact=other_video,
            destination=PublicationJob.Destination.TIKTOK,
            placement=PublicationJob.Placement.VIDEO,
            caption_text="Explicit persisted caption.",
        )
        self.assertEqual(other_job.caption_text, "Explicit persisted caption.")

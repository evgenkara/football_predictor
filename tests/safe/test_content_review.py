import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from content_engine.models import DailyContentPlan, PublicationJob
from content_engine.services.planning import (
    build_daily_content_plan,
    finalize_daily_content_plan,
)
from content_engine.services.review import (
    ReviewArtifactUnavailable,
    approve_daily_plan,
    approve_selection_group,
    get_review_plan,
    get_review_queue,
    reject_selection_group,
    resolve_review_artifact,
    update_selection_caption,
    update_selection_planned_time,
)
from tests.safe.test_daily_content_planner import (
    NOW,
    PLANNING_DATE,
    PlannerFixtureMixin,
)


REVIEW_NOW = NOW + timedelta(minutes=20)


class ReviewFixtureMixin(PlannerFixtureMixin):
    def create_video_plan(self, suffix="review-video"):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            "match_preview",
            match,
            suffix,
        )
        render = self.create_video(item, suffix)
        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        finalized = finalize_daily_content_plan(result.plan, now=NOW + timedelta(minutes=5))
        return finalized.plan, finalized.items, render

    def create_representative_plan(self):
        video_match = self.create_match(
            datetime(2026, 9, 4, 18, tzinfo=timezone.utc)
        )
        video_item = self.create_single_match_content(
            "prediction_of_day", video_match, "review-representative-video"
        )
        video = self.create_video(video_item, "review-representative-video")

        image_match = self.create_match(
            datetime(2026, 9, 5, 16, tzinfo=timezone.utc)
        )
        image_item = self.create_single_match_content(
            "match_preview", image_match, "review-representative-image"
        )
        graphic = self.create_graphic(image_item, "review-representative-image")

        carousel_item = self.create_weekend_content("review-representative-carousel")
        carousel = self.create_carousel(carousel_item, "review-representative-carousel")

        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        finalized = finalize_daily_content_plan(result.plan, now=NOW + timedelta(minutes=5))
        return finalized.plan, finalized.items, video, graphic, carousel

    @staticmethod
    def group_keys(items):
        return list(dict.fromkeys(item.selection_group_key for item in items))


class ReviewAuthorizationAndGroupingTests(ReviewFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        user_model = get_user_model()
        self.staff = user_model.objects.create_user(
            username="review-staff", password="safe-test", is_staff=True
        )
        self.non_staff = user_model.objects.create_user(
            username="review-user", password="safe-test", is_staff=False
        )
        self.plan, self.items, *_ = self.create_representative_plan()

    def test_queue_requires_staff_and_staff_can_open_it(self):
        url = reverse("content_review:queue")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.non_staff)
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "content_engine/review_queue.html")

    def test_cross_posted_jobs_render_as_one_selection_with_all_badges(self):
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("content_review:plan-detail", args=[self.plan.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="selection-card"', count=3)
        self.assertContains(response, "Instagram")
        self.assertContains(response, "Facebook")
        self.assertContains(response, "TikTok")
        self.assertContains(response, "YouTube")
        self.assertContains(response, "3")
        snapshot = get_review_plan(self.plan.pk)
        self.assertEqual(snapshot.selection_count, 3)
        self.assertEqual(snapshot.job_count, 7)
        self.assertEqual(len(snapshot.selections[0].destinations), 4)

    def test_queue_snapshot_is_bounded_and_reports_progress_and_slots(self):
        with self.assertNumQueries(3):
            queue = get_review_queue(page=1)
        self.assertEqual(len(queue.rows), 1)
        row = queue.rows[0]
        self.assertEqual((row.selection_count, row.job_count), (3, 7))
        self.assertEqual((row.reviewed_count, row.pending_count), (0, 3))
        self.assertEqual(len(row.slots), 3)

        with self.assertNumQueries(3):
            snapshot = get_review_plan(self.plan.pk)
        self.assertEqual((snapshot.selection_count, snapshot.job_count), (3, 7))

    def test_all_review_writes_require_staff_and_csrf(self):
        group_key = self.items[0].selection_group_key
        endpoints = (
            ("approve-group", [self.plan.pk, group_key], {}),
            ("reject-group", [self.plan.pk, group_key], {}),
            ("edit-caption", [self.plan.pk, group_key], {"caption_text": "Safe"}),
            (
                "edit-planned-time",
                [self.plan.pk, group_key],
                {"scheduled_for": "2026-09-04T10:00"},
            ),
            ("approve-all", [self.plan.pk], {}),
        )
        for name, args, payload in endpoints:
            url = reverse(f"content_review:{name}", args=args)
            with self.subTest(name=name, user="anonymous"):
                self.client.logout()
                self.assertEqual(self.client.post(url, payload).status_code, 302)
            with self.subTest(name=name, user="non-staff"):
                self.client.force_login(self.non_staff)
                self.assertEqual(self.client.post(url, payload).status_code, 302)

        self.client.force_login(self.staff)
        for name, args, _ in endpoints:
            with self.subTest(name=name, method="GET"):
                self.assertEqual(
                    self.client.get(
                        reverse(f"content_review:{name}", args=args)
                    ).status_code,
                    405,
                )

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.staff)
        for name, args, payload in endpoints:
            with self.subTest(name=name, csrf="missing"):
                response = csrf_client.post(
                    reverse(f"content_review:{name}", args=args), payload
                )
                self.assertEqual(response.status_code, 403)


class ReviewPreviewTests(ReviewFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.staff = get_user_model().objects.create_user(
            username="preview-staff", password="safe-test", is_staff=True
        )
        self.plan, self.items, self.video, self.graphic, self.carousel = (
            self.create_representative_plan()
        )

    def _write_fixture(self, root, logical_path, payload):
        target = Path(root, *Path(logical_path).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return target

    def test_video_and_single_image_preview_exact_pinned_files(self):
        video_job = next(
            item.publication_job
            for item in self.items
            if item.publication_job.render_id
        )
        image_job = next(
            item.publication_job for item in self.items if item.publication_job.graphic_render_id
        )
        with TemporaryDirectory() as root:
            self._write_fixture(root, self.video.artifact_path, b"video-fixture")
            self._write_fixture(root, self.graphic.artifact_path, b"image-fixture")
            with override_settings(BASE_DIR=Path(root)):
                self.client.force_login(self.staff)
                video_response = self.client.get(
                    reverse("content_review:artifact-preview", args=[video_job.pk])
                )
                image_response = self.client.get(
                    reverse("content_review:artifact-preview", args=[image_job.pk])
                )
                self.assertEqual(video_response.status_code, 200)
                self.assertEqual(video_response["Content-Type"], "video/mp4")
                self.assertEqual(b"".join(video_response.streaming_content), b"video-fixture")
                self.assertEqual(image_response.status_code, 200)
                self.assertEqual(image_response["Content-Type"], "image/png")
                self.assertEqual(b"".join(image_response.streaming_content), b"image-fixture")

    def test_carousel_positions_map_to_ordered_persisted_slides(self):
        job = next(
            item.publication_job
            for item in self.items
            if item.publication_job.carousel_render_id
        )
        slides = list(self.carousel.slides.order_by("position"))
        with TemporaryDirectory() as root:
            for slide in slides:
                self._write_fixture(
                    root,
                    slide.artifact_path,
                    f"slide-{slide.position}".encode(),
                )
            with override_settings(BASE_DIR=Path(root)):
                self.client.force_login(self.staff)
                for slide in slides:
                    response = self.client.get(
                        reverse(
                            "content_review:artifact-slide-preview",
                            args=[job.pk, slide.position],
                        )
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        b"".join(response.streaming_content),
                        f"slide-{slide.position}".encode(),
                    )

    def test_preview_missing_file_and_invalid_positions_return_404(self):
        video_job = next(
            item.publication_job
            for item in self.items
            if item.publication_job.render_id
        )
        carousel_job = next(
            item.publication_job for item in self.items if item.publication_job.carousel_render_id
        )
        with TemporaryDirectory() as root, override_settings(BASE_DIR=Path(root)):
            self.client.force_login(self.staff)
            self.assertEqual(
                self.client.get(
                    reverse("content_review:artifact-preview", args=[video_job.pk])
                ).status_code,
                404,
            )
            self.assertEqual(
                self.client.get(
                    reverse(
                        "content_review:artifact-slide-preview",
                        args=[carousel_job.pk, 999],
                    )
                ).status_code,
                404,
            )

    def test_forged_path_is_rejected_and_one_job_cannot_serve_another_artifact(self):
        video_jobs = [item.publication_job for item in self.items if item.publication_job.render_id]
        image_job = next(
            item.publication_job for item in self.items if item.publication_job.graphic_render_id
        )
        with TemporaryDirectory() as root:
            self._write_fixture(root, self.graphic.artifact_path, b"other-job")
            with self.assertRaises(ReviewArtifactUnavailable):
                resolve_review_artifact(video_jobs[0].pk, artifact_root=root)

            original = self.video.artifact_path
            type(self.video).objects.filter(pk=self.video.pk).update(
                artifact_path="../forged.mp4"
            )
            self.video.refresh_from_db()
            with self.assertRaises(ReviewArtifactUnavailable):
                resolve_review_artifact(video_jobs[0].pk, artifact_root=root)
            type(self.video).objects.filter(pk=self.video.pk).update(artifact_path=original)

            resolved = resolve_review_artifact(image_job.pk, artifact_root=root)
            self.assertEqual(resolved.path.read_bytes(), b"other-job")

    def test_preview_requires_staff_and_makes_no_network_request(self):
        video_job = next(
            item.publication_job
            for item in self.items
            if item.publication_job.render_id
        )
        url = reverse("content_review:artifact-preview", args=[video_job.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        non_staff = get_user_model().objects.create_user(
            username="preview-non-staff", password="safe-test", is_staff=False
        )
        self.client.force_login(non_staff)
        self.assertEqual(self.client.get(url).status_code, 302)
        with TemporaryDirectory() as root:
            self._write_fixture(root, self.video.artifact_path, b"video")
            with override_settings(BASE_DIR=Path(root)), patch.object(
                socket, "create_connection"
            ) as create_connection, patch.object(socket.socket, "connect") as connect:
                self.client.force_login(self.staff)
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                b"".join(response.streaming_content)
        create_connection.assert_not_called()
        connect.assert_not_called()


class ReviewApprovalTests(ReviewFixtureMixin, TestCase):
    def test_group_approval_schedules_all_destinations_and_completes_plan(self):
        plan, items, _ = self.create_video_plan("approve-group")
        group_key = items[0].selection_group_key
        intended = items[0].scheduled_for
        result = approve_selection_group(plan.pk, group_key, now=REVIEW_NOW)

        self.assertEqual(result.disposition, "scheduled")
        jobs = list(PublicationJob.objects.order_by("id"))
        self.assertEqual(len(jobs), 4)
        self.assertTrue(all(job.status == PublicationJob.Status.SCHEDULED for job in jobs))
        self.assertTrue(all(job.approved_at == REVIEW_NOW for job in jobs))
        self.assertTrue(all(job.scheduled_for == intended for job in jobs))
        self.assertFalse(
            PublicationJob.objects.filter(
                status__in=[
                    PublicationJob.Status.READY_FOR_REVIEW,
                    PublicationJob.Status.PUBLISHING,
                    PublicationJob.Status.PUBLISHED,
                ]
            ).exists()
        )
        plan.refresh_from_db()
        self.assertEqual(plan.status, DailyContentPlan.Status.REVIEWED)
        self.assertEqual(plan.reviewed_at, REVIEW_NOW)

    def test_changed_fingerprint_rolls_back_complete_group(self):
        plan, items, _ = self.create_video_plan("atomic-group")
        PublicationJob.objects.filter(pk=items[-1].publication_job_id).update(
            artifact_fingerprint="b2" * 32
        )
        with self.assertRaisesMessage(ValidationError, "changed after selection"):
            approve_selection_group(
                plan.pk, items[0].selection_group_key, now=REVIEW_NOW
            )
        self.assertFalse(
            PublicationJob.objects.exclude(
                status=PublicationJob.Status.READY_FOR_REVIEW
            ).exists()
        )
        self.assertFalse(PublicationJob.objects.filter(approved_at__isnull=False).exists())

    def test_temporal_revalidation_fails_closed_when_content_becomes_stale(self):
        plan, items, render = self.create_video_plan("approval-stale")
        match = render.content_item.primary_match
        match.start_timestamp = datetime(2026, 9, 4, 7, tzinfo=timezone.utc)
        match.save(update_fields=["start_timestamp"])
        with self.assertRaisesMessage(ValidationError, "temporally eligible"):
            approve_selection_group(
                plan.pk, items[0].selection_group_key, now=REVIEW_NOW
            )
        self.assertFalse(
            PublicationJob.objects.exclude(
                status=PublicationJob.Status.READY_FOR_REVIEW
            ).exists()
        )

    def test_approve_all_validates_then_schedules_every_group_offline(self):
        plan, items, *_ = self.create_representative_plan()
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            result = approve_daily_plan(plan.pk, now=REVIEW_NOW)

        self.assertEqual(result.disposition, "scheduled_all")
        self.assertEqual(PublicationJob.objects.count(), 7)
        self.assertFalse(
            PublicationJob.objects.exclude(status=PublicationJob.Status.SCHEDULED).exists()
        )
        for item in items:
            item.publication_job.refresh_from_db()
            self.assertEqual(item.publication_job.scheduled_for, item.scheduled_for)
        plan.refresh_from_db()
        self.assertEqual(plan.status, DailyContentPlan.Status.REVIEWED)
        self.assertEqual(plan.reviewed_at, REVIEW_NOW)
        create_connection.assert_not_called()
        connect.assert_not_called()

    def test_approve_all_is_atomic_when_one_destination_is_invalid(self):
        plan, items, *_ = self.create_representative_plan()
        PublicationJob.objects.filter(pk=items[-1].publication_job_id).update(
            artifact_fingerprint="b2" * 32
        )
        with self.assertRaises(ValidationError):
            approve_daily_plan(plan.pk, now=REVIEW_NOW)
        self.assertFalse(
            PublicationJob.objects.exclude(
                status=PublicationJob.Status.READY_FOR_REVIEW
            ).exists()
        )

    def test_empty_plan_can_complete_without_jobs(self):
        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        finalized = finalize_daily_content_plan(
            result.plan, now=NOW + timedelta(minutes=5)
        )
        approve_daily_plan(finalized.plan.pk, now=REVIEW_NOW)
        finalized.plan.refresh_from_db()
        self.assertEqual(finalized.plan.status, DailyContentPlan.Status.REVIEWED)
        self.assertEqual(PublicationJob.objects.count(), 0)


class ReviewRejectionAndIdempotencyTests(ReviewFixtureMixin, TestCase):
    def test_partial_rejection_then_approval_completes_plan(self):
        plan, items, *_ = self.create_representative_plan()
        first, second, third = self.group_keys(items)
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            reject_selection_group(plan.pk, first, now=REVIEW_NOW)
        create_connection.assert_not_called()
        connect.assert_not_called()
        plan.refresh_from_db()
        self.assertEqual(plan.status, DailyContentPlan.Status.READY_FOR_REVIEW)
        first_jobs = PublicationJob.objects.filter(
            daily_plan_item__selection_group_key=first
        )
        self.assertFalse(first_jobs.exclude(status=PublicationJob.Status.CANCELLED).exists())
        self.assertFalse(
            PublicationJob.objects.filter(
                daily_plan_item__selection_group_key__in=[second, third]
            ).exclude(status=PublicationJob.Status.READY_FOR_REVIEW).exists()
        )

        approve_selection_group(plan.pk, second, now=REVIEW_NOW)
        plan.refresh_from_db()
        self.assertEqual(plan.status, DailyContentPlan.Status.READY_FOR_REVIEW)
        reject_selection_group(plan.pk, third, now=REVIEW_NOW)
        plan.refresh_from_db()
        self.assertEqual(plan.status, DailyContentPlan.Status.REVIEWED)
        self.assertEqual(plan.reviewed_at, REVIEW_NOW)

    def test_double_approve_is_safe_and_opposite_decision_fails(self):
        plan, items, _ = self.create_video_plan("double-approve")
        group = items[0].selection_group_key
        first = approve_selection_group(plan.pk, group, now=REVIEW_NOW)
        scheduled = list(PublicationJob.objects.values_list("pk", "scheduled_for"))
        second = approve_selection_group(
            plan.pk, group, now=REVIEW_NOW + timedelta(minutes=1)
        )
        self.assertEqual(first.disposition, "scheduled")
        self.assertEqual(second.disposition, "already_scheduled")
        self.assertEqual(scheduled, list(PublicationJob.objects.values_list("pk", "scheduled_for")))
        with self.assertRaises(ValidationError):
            reject_selection_group(plan.pk, group, now=REVIEW_NOW)

    def test_double_reject_is_safe_and_opposite_decision_fails(self):
        plan, items, _ = self.create_video_plan("double-reject")
        group = items[0].selection_group_key
        first = reject_selection_group(plan.pk, group, now=REVIEW_NOW)
        second = reject_selection_group(
            plan.pk, group, now=REVIEW_NOW + timedelta(minutes=1)
        )
        self.assertEqual(first.disposition, "rejected")
        self.assertEqual(second.disposition, "already_rejected")
        self.assertEqual(PublicationJob.objects.count(), 4)
        with self.assertRaises(ValidationError):
            approve_selection_group(plan.pk, group, now=REVIEW_NOW)


class ReviewEditingTests(ReviewFixtureMixin, TestCase):
    def test_caption_edit_updates_all_pending_jobs_and_is_immutable_after_approval(self):
        plan, items, _ = self.create_video_plan("caption-edit")
        group = items[0].selection_group_key
        update_selection_caption(plan.pk, group, "  Exact edited caption.  ")
        self.assertEqual(
            set(PublicationJob.objects.values_list("caption_text", flat=True)),
            {"Exact edited caption."},
        )
        approve_selection_group(plan.pk, group, now=REVIEW_NOW)
        with self.assertRaises(ValidationError):
            update_selection_caption(plan.pk, group, "Changed after approval")

    def test_caption_validation_rejects_empty_control_and_excessive_text(self):
        plan, items, _ = self.create_video_plan("caption-validation")
        group = items[0].selection_group_key
        for value in ("  ", "bad\x00caption", "bad\x7fcaption", "x" * 5001):
            with self.subTest(value_length=len(value)), self.assertRaises(ValidationError):
                update_selection_caption(plan.pk, group, value)

    def test_valid_time_edit_updates_every_item_but_not_publication_schedule(self):
        plan, items, _ = self.create_video_plan("time-edit")
        group = items[0].selection_group_key
        new_time = datetime(2026, 9, 4, 8, tzinfo=timezone.utc)
        update_selection_planned_time(
            plan.pk, group, new_time, now=REVIEW_NOW
        )
        self.assertEqual(
            set(
                plan.items.filter(selection_group_key=group).values_list(
                    "scheduled_for", flat=True
                )
            ),
            {new_time},
        )
        self.assertFalse(
            PublicationJob.objects.filter(scheduled_for__isnull=False).exists()
        )

    def test_time_edit_rejects_past_wrong_date_and_temporally_stale_values(self):
        plan, items, _ = self.create_video_plan("time-invalid")
        group = items[0].selection_group_key
        values = (
            REVIEW_NOW - timedelta(minutes=1),
            datetime(2026, 9, 5, 8, tzinfo=timezone.utc),
            datetime(2026, 9, 4, 17, tzinfo=timezone.utc),
        )
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                update_selection_planned_time(
                    plan.pk, group, value, now=REVIEW_NOW
                )

    def test_reviewed_plan_rejects_new_caption_and_time_actions(self):
        plan, items, _ = self.create_video_plan("reviewed-edit")
        group = items[0].selection_group_key
        approve_selection_group(plan.pk, group, now=REVIEW_NOW)
        with self.assertRaises(ValidationError):
            update_selection_caption(plan.pk, group, "No longer editable")
        with self.assertRaises(ValidationError):
            update_selection_planned_time(
                plan.pk,
                group,
                datetime(2026, 9, 4, 8, tzinfo=timezone.utc),
                now=REVIEW_NOW,
            )

        plan.refresh_from_db()
        plan.reviewed_at = REVIEW_NOW + timedelta(minutes=1)
        with self.assertRaisesMessage(ValidationError, "timestamp is immutable"):
            plan.save(update_fields=["reviewed_at"])


class ReviewNoNetworkViewTests(ReviewFixtureMixin, TestCase):
    def test_queue_detail_and_actions_make_no_network_or_publishing_transition(self):
        staff = get_user_model().objects.create_user(
            username="offline-reviewer", password="safe-test", is_staff=True
        )
        plan, items, _ = self.create_video_plan("offline-view")
        group = items[0].selection_group_key
        self.client.force_login(staff)
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            self.assertEqual(
                self.client.get(reverse("content_review:queue")).status_code, 200
            )
            self.assertEqual(
                self.client.get(
                    reverse("content_review:plan-detail", args=[plan.pk])
                ).status_code,
                200,
            )
            response = self.client.post(
                reverse("content_review:approve-group", args=[plan.pk, group])
            )
            self.assertEqual(response.status_code, 302)

        create_connection.assert_not_called()
        connect.assert_not_called()
        self.assertFalse(
            PublicationJob.objects.filter(
                status__in=[
                    PublicationJob.Status.PUBLISHING,
                    PublicationJob.Status.PUBLISHED,
                ]
            ).exists()
        )

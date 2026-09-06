import socket
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase

from content_engine.models import (
    CarouselRender,
    CarouselSlideRender,
    ContentItem,
    ContentRender,
    DailyContentPlan,
    DailyContentPlanItem,
    GraphicRender,
    PublicationJob,
)
from content_engine.services.planning import (
    DailyContentPolicyV1,
    build_daily_content_plan,
    finalize_daily_content_plan,
)
from content_engine.services.publications import create_publication_job
from football.models import Match, Season, Team, Tournament


SHA_A = "a1" * 32
SHA_B = "b2" * 32
PLANNING_DATE = date(2026, 9, 4)
NOW = datetime(2026, 9, 4, 5, 0, tzinfo=timezone.utc)


def iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class PlannerFixtureMixin:
    def setUp(self):
        super().setUp()
        # Explicit synthetic policy choice; production defaults have no privacy fallback.
        self.enterContext(patch.object(DailyContentPolicyV1, "slots", tuple(
            replace(slot, targets=tuple(
                replace(target, visibility="private") if target.destination == "youtube" else target
                for target in slot.targets
            )) for slot in DailyContentPolicyV1.slots
        )))
        self.tournament = Tournament.objects.create(name="Planner League")
        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026/27",
        )
        self.team_counter = 0
        self.artifact_counter = 0

    def create_match(self, kickoff, *, status="scheduled"):
        self.team_counter += 1
        home = Team.objects.create(name=f"Home {self.team_counter}")
        away = Team.objects.create(name=f"Away {self.team_counter}")
        return Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=kickoff,
            status=status,
        )

    def create_single_match_content(self, content_type, match, suffix):
        return ContentItem.objects.create(
            content_key=f"planner-content:{suffix}",
            content_type=content_type,
            status=ContentItem.Status.RENDERED,
            primary_match=match,
            title=f"{suffix} title",
            hook=f"{suffix} hook",
            structured_payload={
                "match": {
                    "id": match.pk,
                    "kickoff_at": iso(match.start_timestamp),
                },
                "cta": {"text": "More football stories in Magicscore."},
            },
        )

    def create_weekend_content(self, suffix="weekend", *, relevant=True):
        if relevant:
            start = datetime(2026, 9, 4, 9, 0, tzinfo=timezone.utc)
            end = datetime(2026, 9, 6, 21, 0, tzinfo=timezone.utc)
        else:
            start = datetime(2026, 8, 28, 9, 0, tzinfo=timezone.utc)
            end = datetime(2026, 8, 30, 21, 0, tzinfo=timezone.utc)
        return ContentItem.objects.create(
            content_key=f"planner-content:{suffix}",
            content_type=ContentItem.ContentType.WEEKEND_RADAR,
            status=ContentItem.Status.RENDERED,
            title="Weekend Radar",
            hook="Matches to watch this weekend.",
            structured_payload={
                "weekend_radar": {
                    "timezone": "Europe/Kyiv",
                    "weekend_start": iso(start),
                    "weekend_end": iso(end),
                },
                "cta": {"text": "More football stories in Magicscore."},
            },
        )

    def create_round_content(self, kickoff, suffix="round"):
        return ContentItem.objects.create(
            content_key=f"planner-content:{suffix}",
            content_type=ContentItem.ContentType.ROUND_IN_60,
            status=ContentItem.Status.RENDERED,
            title="Round Results",
            hook="The round in review.",
            structured_payload={
                "round_in_60": {"result_matches": [{"kickoff": iso(kickoff)}]},
                "cta": {"text": "More football stories in Magicscore."},
            },
        )

    def create_video(self, item, suffix, *, valid=True, sha=SHA_A):
        self.artifact_counter += 1
        return ContentRender.objects.create(
            render_key=f"planner-video:{suffix}:{self.artifact_counter}",
            content_item=item,
            status=ContentRender.Status.SUCCEEDED,
            renderer_name="magicscore_vertical" if valid else "",
            renderer_version="fc007b2.visual.v1" if valid else "",
            width=1080 if valid else None,
            height=1920 if valid else None,
            fps=30.0 if valid else None,
            duration_ms=30_000 if valid else None,
            artifact_path=(
                f"artifacts/content/renders/{suffix}-{self.artifact_counter}.mp4"
                if valid
                else ""
            ),
            artifact_sha256=sha if valid else "",
            finished_at=NOW if valid else None,
        )

    def create_graphic(self, item, suffix, *, sha=SHA_A):
        self.artifact_counter += 1
        return GraphicRender.objects.create(
            render_key=f"planner-graphic:{suffix}:{self.artifact_counter}",
            content_item=item,
            surface=GraphicRender.Surface.POST,
            artifact_path=(
                f"artifacts/content/graphics/post/{suffix}-{self.artifact_counter}.png"
            ),
            width=1080,
            height=1350,
            sha256=sha,
            file_size_bytes=12_345,
            renderer_name="magicscore_graphic",
            renderer_version="gc005.v1",
        )

    def create_carousel(self, item, suffix):
        self.artifact_counter += 1
        carousel_format = (
            CarouselRender.CarouselFormat.WEEKEND_RADAR
            if item.content_type == ContentItem.ContentType.WEEKEND_RADAR
            else CarouselRender.CarouselFormat.ROUND_IN_60
        )
        parent = CarouselRender.objects.create(
            render_key=f"planner-carousel:{suffix}:{self.artifact_counter}",
            content_item=item,
            carousel_format=carousel_format,
            slide_count=5,
            manifest_path=f"artifacts/content/graphics/carousels/{suffix}/manifest.json",
            manifest_sha256=SHA_A,
            manifest_file_size_bytes=2048,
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


class DailyPlannerBasicTests(PlannerFixtureMixin, TestCase):
    def test_unspecified_target_visibility_does_not_invent_youtube_privacy(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content("match_preview", match, "no-visibility")
        self.create_video(item, "no-visibility")
        slots = tuple(replace(slot, targets=tuple(replace(target, visibility=None)
                      for target in slot.targets)) for slot in DailyContentPolicyV1.slots)
        with patch.object(DailyContentPolicyV1, "slots", slots):
            build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(set(PublicationJob.objects.values_list("destination", flat=True)),
                         {"instagram", "facebook", "tiktok"})

    def test_representative_plan_is_ordered_diverse_and_cross_posted(self):
        first_match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        other_match = self.create_match(datetime(2026, 9, 5, 16, tzinfo=timezone.utc))
        video_item = self.create_single_match_content(
            ContentItem.ContentType.PREDICTION_OF_DAY,
            first_match,
            "daily-video",
        )
        self.create_video(video_item, "daily-video")
        fallback_video = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW,
            other_match,
            "fallback-video",
        )
        self.create_video(fallback_video, "fallback-video")

        same_match_image = self.create_single_match_content(
            ContentItem.ContentType.PREDICTION_OF_DAY,
            first_match,
            "same-match-image",
        )
        self.create_graphic(same_match_image, "same-match-image")
        diverse_image = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW,
            other_match,
            "diverse-image",
        )
        selected_graphic = self.create_graphic(diverse_image, "diverse-image")
        weekend = self.create_weekend_content()
        selected_carousel = self.create_carousel(weekend, "weekend")

        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        self.assertEqual(result.plan.status, DailyContentPlan.Status.DRAFT)
        self.assertEqual(result.plan.timezone, "Europe/Kyiv")
        self.assertEqual(result.plan.policy_version, "v1")
        self.assertEqual([item.position for item in result.items], list(range(7)))
        self.assertEqual(
            [item.slot_key for item in result.items],
            ["morning_video"] * 4
            + ["afternoon_single_image"] * 2
            + ["evening_carousel"],
        )
        groups = {item.selection_group_key for item in result.items}
        self.assertEqual(len(groups), 3)
        video_jobs = [item.publication_job for item in result.items[:4]]
        self.assertTrue(all(job.render.content_item_id == video_item.pk for job in video_jobs))
        self.assertEqual(
            {(job.destination, job.placement) for job in video_jobs},
            {
                ("instagram", "reel"),
                ("facebook", "reel"),
                ("tiktok", "video"),
                ("youtube", "short"),
            },
        )
        self.assertTrue(
            all(
                item.publication_job.graphic_render_id == selected_graphic.pk
                for item in result.items[4:6]
            )
        )
        self.assertEqual(result.items[6].publication_job.carousel_render_id, selected_carousel.pk)
        self.assertTrue(all(item.publication_job.status == "draft" for item in result.items))
        self.assertTrue(all(item.publication_job.scheduled_for is None for item in result.items))
        self.assertEqual(
            [item.scheduled_for.hour for item in result.items],
            [6] * 4 + [11] * 2 + [16],
        )

    def test_no_carousel_produces_valid_partial_plan(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        video = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "partial-video"
        )
        image = self.create_single_match_content(
            ContentItem.ContentType.STAT_BATTLE, match, "partial-image"
        )
        self.create_video(video, "partial-video")
        self.create_graphic(image, "partial-image")

        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        self.assertEqual(len(result.items), 6)
        self.assertNotIn("evening_carousel", {item.slot_key for item in result.items})

    def test_empty_and_late_day_plans_are_safe(self):
        empty = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(empty.items, ())

        late_date = date(2026, 9, 5)
        match = self.create_match(datetime(2026, 9, 6, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "late"
        )
        self.create_video(item, "late")
        late = build_daily_content_plan(
            planning_date=late_date,
            now=datetime(2026, 9, 5, 21, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(late.items, ())
        self.assertFalse(
            DailyContentPlanItem.objects.filter(scheduled_for__lte=datetime(2026, 9, 5, 21, 0, tzinfo=timezone.utc)).exists()
        )


class DailyPlannerTemporalTests(PlannerFixtureMixin, TestCase):
    def _video_plan_for(self, kickoff, *, status="scheduled", content_type=None):
        match = self.create_match(kickoff, status=status)
        item = self.create_single_match_content(
            content_type or ContentItem.ContentType.MATCH_PREVIEW,
            match,
            f"temporal-{self.team_counter}",
        )
        self.create_video(item, f"temporal-{self.team_counter}")
        return build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

    def test_upcoming_pre_match_is_accepted(self):
        result = self._video_plan_for(datetime(2026, 9, 4, 9, tzinfo=timezone.utc))
        self.assertEqual(len(result.items), 4)

    def test_pre_match_after_kickoff_is_rejected(self):
        result = self._video_plan_for(datetime(2026, 9, 4, 5, 30, tzinfo=timezone.utc))
        self.assertEqual(result.items, ())

    def test_pre_match_inside_two_hour_lead_is_rejected(self):
        result = self._video_plan_for(datetime(2026, 9, 4, 7, 30, tzinfo=timezone.utc))
        self.assertEqual(result.items, ())

    def test_fresh_post_match_is_accepted_and_stale_is_rejected(self):
        fresh = self._video_plan_for(
            datetime(2026, 9, 3, 20, tzinfo=timezone.utc),
            status="finished",
            content_type=ContentItem.ContentType.POST_MATCH_RECAP,
        )
        self.assertEqual(len(fresh.items), 4)

    def test_stale_post_match_is_rejected(self):
        result = self._video_plan_for(
            datetime(2026, 9, 2, 17, tzinfo=timezone.utc),
            status="finished",
            content_type=ContentItem.ContentType.POST_MATCH_RECAP,
        )
        self.assertEqual(result.items, ())

    def test_weekend_window_relevance(self):
        relevant = self.create_weekend_content(relevant=True)
        self.create_carousel(relevant, "relevant-weekend")
        accepted = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(len(accepted.items), 1)

    def test_irrelevant_weekend_is_rejected(self):
        irrelevant = self.create_weekend_content(relevant=False)
        self.create_carousel(irrelevant, "irrelevant-weekend")
        rejected = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(rejected.items, ())

    def test_fresh_round_results_are_accepted(self):
        recap = self.create_round_content(
            datetime(2026, 9, 3, 20, tzinfo=timezone.utc), "fresh-round"
        )
        self.create_carousel(recap, "fresh-round")
        accepted = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(len(accepted.items), 1)

    def test_stale_round_results_are_rejected(self):
        recap = self.create_round_content(
            datetime(2026, 9, 2, 3, tzinfo=timezone.utc), "stale-round"
        )
        self.create_carousel(recap, "stale-round")
        rejected = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(rejected.items, ())


class DailyPlannerPinningAndIdempotencyTests(PlannerFixtureMixin, TestCase):
    def test_newest_valid_artifact_is_pinned_and_later_render_does_not_change_plan(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.PREDICTION_OF_DAY, match, "pinning"
        )
        older = self.create_video(item, "older", sha=SHA_A)
        selected = self.create_video(item, "selected", sha=SHA_B)

        first = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertTrue(
            all(plan_item.publication_job.render_id == selected.pk for plan_item in first.items)
        )
        self.assertFalse(
            any(plan_item.publication_job.render_id == older.pk for plan_item in first.items)
        )

        self.create_video(item, "new-after-plan", sha=SHA_A)
        repeated = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        self.assertEqual(repeated.plan.pk, first.plan.pk)
        self.assertEqual(
            [plan_item.pk for plan_item in repeated.items],
            [plan_item.pk for plan_item in first.items],
        )
        self.assertTrue(
            all(plan_item.publication_job.render_id == selected.pk for plan_item in repeated.items)
        )

    def test_invalid_newest_render_is_skipped_and_other_content_artifact_cannot_enter(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        selected_item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "valid-owner"
        )
        valid = self.create_video(selected_item, "valid")
        self.create_video(selected_item, "invalid", valid=False)
        other_match = self.create_match(
            datetime(2026, 9, 4, 7, tzinfo=timezone.utc)
        )
        other_item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, other_match, "other-owner"
        )
        self.create_video(other_item, "other")

        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        selected_ids = {item.publication_job.render_id for item in result.items}
        self.assertEqual(selected_ids, {valid.pk})
        self.assertTrue(
            all(
                item.publication_job.render.content_item_id == selected_item.pk
                for item in result.items
            )
        )

    def test_same_request_creates_no_duplicate_rows(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "idempotent"
        )
        self.create_video(item, "idempotent")
        first = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        second = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        self.assertEqual(first.plan.pk, second.plan.pk)
        self.assertEqual(
            [item.pk for item in first.items], [item.pk for item in second.items]
        )
        self.assertEqual(DailyContentPlan.objects.count(), 1)
        self.assertEqual(DailyContentPlanItem.objects.count(), 4)
        self.assertEqual(PublicationJob.objects.count(), 4)

    def test_published_destination_is_not_presented_as_a_new_plan_item(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "published-target"
        )
        render = self.create_video(item, "published-target")
        published = create_publication_job(
            content_item=item,
            artifact=render,
            destination=PublicationJob.Destination.INSTAGRAM,
            placement=PublicationJob.Placement.REEL,
        )
        PublicationJob.objects.filter(pk=published.pk).update(
            status=PublicationJob.Status.PUBLISHED,
            approved_at=NOW - timedelta(hours=1),
            published_at=NOW - timedelta(minutes=30),
        )

        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        self.assertEqual(len(result.items), 3)
        self.assertNotIn(
            (PublicationJob.Destination.INSTAGRAM, PublicationJob.Placement.REEL),
            {
                (plan_item.publication_job.destination, plan_item.publication_job.placement)
                for plan_item in result.items
            },
        )
        self.assertEqual(PublicationJob.objects.count(), 4)


class DailyPlannerFinalizationTests(PlannerFixtureMixin, TestCase):
    def test_finalization_only_submits_for_review_and_never_approves_or_schedules(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "finalize"
        )
        self.create_video(item, "finalize")
        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)

        with patch(
            "content_engine.services.publications.approve_publication_job"
        ) as approve:
            finalized = finalize_daily_content_plan(
                result.plan,
                now=NOW + timedelta(minutes=15),
            )

        approve.assert_not_called()
        self.assertEqual(finalized.plan.status, DailyContentPlan.Status.READY_FOR_REVIEW)
        jobs = PublicationJob.objects.order_by("id")
        self.assertTrue(all(job.status == PublicationJob.Status.READY_FOR_REVIEW for job in jobs))
        self.assertTrue(all(job.approved_at is None for job in jobs))
        self.assertTrue(all(job.scheduled_for is None for job in jobs))

    def test_finalization_detects_changed_pinned_artifact(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "changed"
        )
        render = self.create_video(item, "changed")
        result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
        ContentRender.objects.filter(pk=render.pk).update(artifact_sha256=SHA_B)

        with self.assertRaisesMessage(ValidationError, "changed after selection"):
            finalize_daily_content_plan(result.plan, now=NOW + timedelta(minutes=15))

        result.plan.refresh_from_db()
        self.assertEqual(result.plan.status, DailyContentPlan.Status.DRAFT)
        self.assertFalse(
            PublicationJob.objects.exclude(status=PublicationJob.Status.DRAFT).exists()
        )

    def test_full_planner_and_finalization_make_no_network_requests(self):
        match = self.create_match(datetime(2026, 9, 4, 18, tzinfo=timezone.utc))
        item = self.create_single_match_content(
            ContentItem.ContentType.MATCH_PREVIEW, match, "offline"
        )
        self.create_video(item, "offline")
        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket, "connect"
        ) as connect:
            result = build_daily_content_plan(planning_date=PLANNING_DATE, now=NOW)
            finalize_daily_content_plan(result.plan, now=NOW + timedelta(minutes=15))

        create_connection.assert_not_called()
        connect.assert_not_called()

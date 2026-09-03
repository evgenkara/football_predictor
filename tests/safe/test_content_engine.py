import ast
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase

from content_engine.models import ContentItem, ContentRender, PublicationJob
from content_engine.services.items import (
    OfficialPredictionUnavailable,
    create_content_item,
    create_prediction_backed_content_item,
)
from content_engine.services.publications import create_publication_job
from content_engine.services.renders import create_render_attempt
from football.models import Match, Season, Team, Tournament
from predictions.models import ApiFootballPredictionSnapshot, ProspectiveBet
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


class ContentEngineFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.home = Team.objects.create(name="Content Home")
        cls.away = Team.objects.create(name="Content Away")
        cls.other = Team.objects.create(name="Content Other")
        cls.tournament = Tournament.objects.create(name="Content League")
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.kickoff = datetime(2026, 9, 3, 18, 0, tzinfo=timezone.utc)
        cls.match = Match.objects.create(
            home_team=cls.home,
            away_team=cls.away,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=cls.kickoff,
            status="notstarted",
        )
        cls.other_match = Match.objects.create(
            home_team=cls.home,
            away_team=cls.other,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=cls.kickoff + timedelta(days=1),
            status="notstarted",
        )

    def create_snapshot(self, *, match=None, suffix="one", publish=False, hours=8):
        selected_match = match or self.match
        snapshot = create_prediction_snapshot(
            match=selected_match,
            model_run_key=f"magicscore:content-test:{suffix}",
            model_name="content_test",
            model_version="1.0",
            feature_version="content-test.v1",
            calibration_version=None,
            generated_at=selected_match.start_timestamp - timedelta(hours=hours - 1),
            data_cutoff_at=selected_match.start_timestamp - timedelta(hours=hours),
            training_cutoff_at=None,
            training_dataset_id="",
            code_revision="content-test-revision",
            artifact_version="",
            artifact_hash="",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets={
                "match_result": {
                    "home": 0.5,
                    "draw": 0.3,
                    "away": 0.2,
                }
            },
        )
        if publish:
            publish_prediction_snapshot(snapshot)
        return snapshot

    def create_item(self, *, content_key="content:test", **overrides):
        fields = {
            "content_key": content_key,
            "content_type": ContentItem.ContentType.MATCH_PREVIEW,
            "primary_match": self.match,
            "structured_payload": {"source": "test"},
        }
        fields.update(overrides)
        return create_content_item(**fields)

    def create_successful_render(self, *, render_key="render:test", **overrides):
        fields = {
            "render_key": render_key,
            "content_item": self.create_item(content_key=f"content:{render_key}"),
            "status": ContentRender.Status.SUCCEEDED,
        }
        fields.update(overrides)
        return create_render_attempt(**fields)


class ContentItemTests(ContentEngineFixtureMixin, TestCase):
    def test_content_item_can_reference_canonical_match(self):
        item = self.create_item()

        self.assertEqual(item.primary_match, self.match)
        self.assertEqual(self.match.content_items.get(), item)

    def test_content_item_can_reference_prediction_snapshot(self):
        snapshot = self.create_snapshot()
        item = self.create_item(prediction_snapshot=snapshot)

        self.assertEqual(item.prediction_snapshot, snapshot)

    def test_prediction_and_primary_match_mismatch_is_rejected(self):
        snapshot = self.create_snapshot(match=self.other_match)

        with self.assertRaises(ValidationError):
            self.create_item(prediction_snapshot=snapshot)

    def test_dict_structured_payload_is_accepted(self):
        payload = {"sections": {"hook": []}}
        item = self.create_item(structured_payload=payload)

        self.assertEqual(item.structured_payload, payload)

    def test_non_object_structured_payload_is_rejected(self):
        invalid_values = ([], "text", 2, 2.5, True, False, None)

        for index, value in enumerate(invalid_values):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.create_item(
                    content_key=f"content:invalid-payload:{index}",
                    structured_payload=value,
                )

    def test_content_key_is_unique(self):
        self.create_item(content_key="content:stable-key")

        with self.assertRaises((ValidationError, IntegrityError)):
            self.create_item(content_key="content:stable-key")

    def test_supported_content_and_status_choices_are_stable(self):
        self.assertEqual(
            set(ContentItem.ContentType.values),
            {
                "match_preview",
                "prediction_of_day",
                "post_match_recap",
                "stat_battle",
                "weekend_radar",
                "round_in_60",
                "daily_top_matches",
                "data_story",
            },
        )
        self.assertEqual(
            set(ContentItem.Status.values),
            {
                "draft",
                "ready",
                "rendering",
                "rendered",
                "approved",
                "queued",
                "published",
                "failed",
                "archived",
            },
        )
        with self.assertRaises(ValidationError):
            self.create_item(content_type="provider_preview")

    def test_provider_ids_are_not_required_or_stored(self):
        item = self.create_item()
        field_names = {field.name for field in ContentItem._meta.get_fields()}

        self.assertIsNone(self.match.sofascore_id)
        self.assertIsNotNone(item.pk)
        self.assertFalse(
            field_names
            & {
                "provider",
                "fixture_id",
                "sofascore_id",
                "api_football_fixture_id",
                "raw_data",
            }
        )

    def test_source_provenance_cannot_change_after_render_attempt_exists(self):
        item = self.create_item()
        create_render_attempt(render_key="render:locks-source", content_item=item)
        item.primary_match = self.other_match

        with self.assertRaises(ValidationError):
            item.save()


class OfficialPredictionContentTests(ContentEngineFixtureMixin, TestCase):
    def test_prediction_content_persists_exact_official_snapshot(self):
        official = self.create_snapshot(publish=True)

        item = create_prediction_backed_content_item(
            match=self.match,
            content_key="content:official",
            content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
        )

        self.assertEqual(item.primary_match, self.match)
        self.assertEqual(item.prediction_snapshot, official)

    def test_unpublished_snapshot_does_not_replace_official_source(self):
        official = self.create_snapshot(suffix="official", publish=True, hours=10)
        unpublished = self.create_snapshot(suffix="unpublished", hours=6)

        item = create_prediction_backed_content_item(
            match=self.match,
            content_key="content:ignore-unpublished",
            content_type=ContentItem.ContentType.MATCH_PREVIEW,
        )

        self.assertEqual(item.prediction_snapshot, official)
        self.assertNotEqual(item.prediction_snapshot, unpublished)

    def test_api_football_snapshot_never_becomes_content_source(self):
        ApiFootballPredictionSnapshot.objects.create(
            match=self.match,
            fixture_id="external-fixture",
            kickoff=self.kickoff,
            hours_to_kickoff=24.0,
            available=True,
            home_probability=0.4,
            draw_probability=0.3,
            away_probability=0.3,
        )

        with self.assertRaises(OfficialPredictionUnavailable):
            create_prediction_backed_content_item(
                match=self.match,
                content_key="content:no-provider-fallback",
                content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            )
        self.assertFalse(ContentItem.objects.exists())

    def test_prospective_bet_never_becomes_content_source(self):
        ProspectiveBet.objects.create(
            match=self.match,
            kickoff=self.kickoff,
            target_decision_time=self.kickoff - timedelta(minutes=15),
            decision=ProspectiveBet.Decision.NO_ODDS,
        )

        with self.assertRaises(OfficialPredictionUnavailable):
            create_prediction_backed_content_item(
                match=self.match,
                content_key="content:no-bet-fallback",
                content_type=ContentItem.ContentType.PREDICTION_OF_DAY,
            )
        self.assertFalse(ContentItem.objects.exists())

    def test_missing_official_prediction_has_controlled_result(self):
        with self.assertRaises(OfficialPredictionUnavailable) as raised:
            create_prediction_backed_content_item(
                match=self.match,
                content_key="content:missing-official",
                content_type=ContentItem.ContentType.MATCH_PREVIEW,
            )

        self.assertIn(str(self.match.pk), str(raised.exception))


class ContentRenderTests(ContentEngineFixtureMixin, TestCase):
    def test_one_content_item_can_have_multiple_render_attempts(self):
        item = self.create_item()
        first = create_render_attempt(render_key="render:first", content_item=item)
        second = create_render_attempt(render_key="render:second", content_item=item)

        self.assertEqual(list(item.renders.order_by("id")), [first, second])

    def test_render_key_is_unique(self):
        item = self.create_item()
        create_render_attempt(render_key="render:stable", content_item=item)

        with self.assertRaises((ValidationError, IntegrityError)):
            create_render_attempt(render_key="render:stable", content_item=item)

    def test_valid_sha256_is_accepted(self):
        render = create_render_attempt(
            render_key="render:valid-hash",
            content_item=self.create_item(),
            artifact_sha256="A5" * 32,
        )

        self.assertEqual(render.artifact_sha256, "A5" * 32)

    def test_malformed_sha256_is_rejected(self):
        for value in ("abc", "g" * 64, "0" * 63, "0" * 65):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                create_render_attempt(
                    render_key=f"render:bad-hash:{len(value)}:{value[:1]}",
                    content_item=self.create_item(
                        content_key=f"content:bad-hash:{len(value)}:{value[:1]}"
                    ),
                    artifact_sha256=value,
                )

    def test_render_does_not_require_video_file(self):
        render = self.create_successful_render()

        self.assertEqual(render.artifact_path, "")
        self.assertEqual(render.artifact_sha256, "")
        self.assertIsNotNone(render.pk)

    def test_artifact_path_must_be_relative(self):
        for index, value in enumerate(("/tmp/video.mp4", "../video.mp4", "C:\\video.mp4")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                create_render_attempt(
                    render_key=f"render:absolute:{index}",
                    content_item=self.create_item(content_key=f"content:absolute:{index}"),
                    artifact_path=value,
                )


class PublicationJobTests(ContentEngineFixtureMixin, TestCase):
    def test_publication_job_references_render(self):
        render = self.create_successful_render()
        job = create_publication_job(
            publication_key="publication:reference",
            render=render,
            platform=PublicationJob.Platform.YOUTUBE_SHORTS,
        )

        self.assertEqual(job.render, render)
        self.assertEqual(render.publication_jobs.get(), job)

    def test_publication_key_is_unique(self):
        render = self.create_successful_render()
        create_publication_job(
            publication_key="publication:stable",
            render=render,
            platform=PublicationJob.Platform.TIKTOK,
        )

        with self.assertRaises((ValidationError, IntegrityError)):
            create_publication_job(
                publication_key="publication:stable",
                render=render,
                platform=PublicationJob.Platform.FACEBOOK_REELS,
            )

    def test_attempt_count_cannot_be_negative(self):
        with self.assertRaises(ValidationError):
            create_publication_job(
                publication_key="publication:negative",
                render=self.create_successful_render(),
                platform=PublicationJob.Platform.INSTAGRAM_REELS,
                attempt_count=-1,
            )

    def test_supported_platform_values_are_accepted(self):
        self.assertEqual(
            set(PublicationJob.Platform.values),
            {
                "youtube_shorts",
                "instagram_reels",
                "tiktok",
                "facebook_reels",
            },
        )
        for index, platform in enumerate(PublicationJob.Platform.values):
            job = create_publication_job(
                publication_key=f"publication:platform:{index}",
                render=self.create_successful_render(render_key=f"render:platform:{index}"),
                platform=platform,
            )
            self.assertEqual(job.platform, platform)

    def test_publication_requires_no_credentials(self):
        job = create_publication_job(
            publication_key="publication:no-credentials",
            render=self.create_successful_render(),
            platform=PublicationJob.Platform.YOUTUBE_SHORTS,
        )
        field_names = {field.name for field in PublicationJob._meta.get_fields()}

        self.assertIsNotNone(job.pk)
        self.assertFalse(
            field_names
            & {
                "api_key",
                "access_token",
                "refresh_token",
                "oauth_token",
                "password",
                "client_secret",
            }
        )

    def test_publication_creation_makes_no_external_request(self):
        render = self.create_successful_render()

        with patch.object(socket, "create_connection") as create_connection, patch.object(
            socket.socket,
            "connect",
        ) as connect:
            job = create_publication_job(
                publication_key="publication:offline",
                render=render,
                platform=PublicationJob.Platform.TIKTOK,
            )

        create_connection.assert_not_called()
        connect.assert_not_called()
        self.assertIsNotNone(job.pk)

    def test_published_at_is_consistent_with_status(self):
        render = self.create_successful_render()
        timestamp = datetime(2026, 9, 3, 20, 0, tzinfo=timezone.utc)

        with self.assertRaises(ValidationError):
            create_publication_job(
                publication_key="publication:timestamp-draft",
                render=render,
                platform=PublicationJob.Platform.TIKTOK,
                published_at=timestamp,
            )
        with self.assertRaises(ValidationError):
            create_publication_job(
                publication_key="publication:timestamp-missing",
                render=render,
                platform=PublicationJob.Platform.TIKTOK,
                status=PublicationJob.Status.PUBLISHED,
            )

    def test_publication_requires_a_successful_render(self):
        item = self.create_item()
        queued_render = create_render_attempt(
            render_key="render:not-ready",
            content_item=item,
        )

        with self.assertRaises(ValidationError):
            create_publication_job(
                publication_key="publication:not-ready",
                render=queued_render,
                platform=PublicationJob.Platform.TIKTOK,
            )


class ContentEngineBoundaryTests(SimpleTestCase):
    databases = set()

    def test_content_engine_imports_no_providers_or_prediction_engines(self):
        source_root = Path(__file__).resolve().parents[2] / "content_engine"
        forbidden_modules = {
            "football.services.poisson",
            "football.services.elo",
            "football.services.dixon_coles",
            "football.services.online_strength",
            "predictions.services.dataset",
        }
        forbidden_prediction_models = {
            "ApiFootballPredictionSnapshot",
            "ProspectiveBet",
        }
        violations = []

        for source_path in source_root.rglob("*.py"):
            if "migrations" in source_path.parts:
                continue
            tree = ast.parse(source_path.read_text(encoding="utf-8"), source_path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "data_collector" or alias.name.startswith(
                            "data_collector."
                        ):
                            violations.append(f"{source_path.name}: {alias.name}")
                        if alias.name in forbidden_modules:
                            violations.append(f"{source_path.name}: {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    if module == "data_collector" or module.startswith("data_collector."):
                        violations.append(f"{source_path.name}: {module}")
                    if module in forbidden_modules:
                        violations.append(f"{source_path.name}: {module}")
                    if module == "predictions.models":
                        for alias in node.names:
                            if alias.name in forbidden_prediction_models:
                                violations.append(f"{source_path.name}: {alias.name}")

        self.assertEqual(violations, [])

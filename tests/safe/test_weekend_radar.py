"""Safe deterministic coverage for FC-007B.2 Weekend Radar."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from PIL import Image

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset
from content_engine.assets.service import register_team_crest
from content_engine.audio.narration import build_narration_plan
from content_engine.audio.stock import StockMusicError, StockMusicRegistry
from content_engine.formats import get_content_format, registered_content_formats
from content_engine.generation import (
    GenerationDisposition,
    build_weekend_radar_content_key,
    generate_weekend_radar_content,
)
from content_engine.models import ContentItem, ContentRender, TeamCrestAsset
from content_engine.opportunities.weekend_radar import (
    SCORE_WEIGHTS,
    select_weekend_radar,
    weekend_window,
)
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.frames import FrameRenderer
from content_engine.rendering.motion import motion_state
from content_engine.rendering.renderer import RenderError, render_vertical_video
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import RenderInputError, validate_content_item
from content_engine.services.provenance import (
    MatchProvenanceInput,
    attach_match_provenance,
    ordered_match_provenance,
)
from football.models import Match, Season, Team, Tournament
from predictions.services.snapshots import (
    MARKETS_SCHEMA_V1,
    create_prediction_snapshot,
    publish_prediction_snapshot,
)


NOW = datetime(2026, 9, 3, 6, 0, tzinfo=timezone.utc)


class WeekendRadarFixtureMixin:
    def setUp(self):
        super().setUp()
        self.temporary = tempfile.TemporaryDirectory(prefix="weekend-radar-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.asset_root = self.root / "assets"
        self.tournaments = []
        self.seasons = []
        for index in range(4):
            tournament = Tournament.objects.create(
                name=f"League {index + 1}", country_code="GB"
            )
            self.tournaments.append(tournament)
            self.seasons.append(
                Season.objects.create(tournament=tournament, name="2026/27")
            )
        self.teams = []
        for index in range(20):
            team = Team.objects.create(name=f"Team {index + 1}")
            source = self.root / f"crest-{index + 1}.png"
            Image.new(
                "RGBA", (80, 96),
                ((30 + index * 7) % 255, (100 + index * 9) % 255, 180, 255),
            ).save(source)
            register_team_crest(
                team=team,
                source_path=source,
                source_name="fc007b2-test",
                source_reference=f"synthetic crest {index + 1}",
                usage_approved=True,
                asset_root=self.asset_root,
            )
            self.teams.append(team)

    def match(
        self, index, *, kickoff=None, tournament=0, home=None, away=None,
        status="scheduled",
    ):
        return Match.objects.create(
            home_team=self.teams[index * 2] if home is None else home,
            away_team=self.teams[index * 2 + 1] if away is None else away,
            tournament=self.tournaments[tournament],
            season=self.seasons[tournament],
            start_timestamp=kickoff or datetime(
                2026, 9, 4 + index // 3, 12 + index % 3, 0,
                tzinfo=timezone.utc,
            ),
            status=status,
        )

    def snapshot(self, match, *, created_at=None, suffix="one", markets=None):
        snapshot = create_prediction_snapshot(
            match=match,
            model_run_key=f"weekend:{match.pk}:{suffix}",
            model_name="weekend_test",
            model_version="1",
            feature_version="test.v1",
            generated_at=match.start_timestamp - timedelta(hours=3),
            data_cutoff_at=match.start_timestamp - timedelta(hours=4),
            code_revision="weekend-test",
            markets_schema_version=MARKETS_SCHEMA_V1,
            markets=markets or {
                "match_result": {"home": 0.36, "draw": 0.31, "away": 0.33},
                "both_teams_to_score": {"yes": 0.68, "no": 0.32},
                "total_goals": {"2.5": {"over": 0.64, "under": 0.36}},
            },
            created_at=created_at or match.start_timestamp - timedelta(hours=2),
        )
        publish_prediction_snapshot(snapshot)
        return snapshot

    def select(self, **overrides):
        values = {
            "now": NOW,
            "asset_root": self.asset_root,
        }
        values.update(overrides)
        return select_weekend_radar(**values)


class WeekendWindowTests(TestCase):
    def test_friday_to_sunday_window_uses_configured_kyiv_timezone(self):
        window = weekend_window(NOW)
        self.assertEqual(window.timezone, "Europe/Kyiv")
        self.assertEqual(window.start_at, datetime(2026, 9, 4, 9, tzinfo=timezone.utc))
        self.assertEqual(window.end_at, datetime(2026, 9, 6, 21, tzinfo=timezone.utc))

    def test_thursday_and_monday_are_outside(self):
        window = weekend_window(NOW)
        self.assertFalse(window.start_at <= datetime(2026, 9, 3, 18, tzinfo=timezone.utc) < window.end_at)
        self.assertFalse(window.start_at <= datetime(2026, 9, 7, 9, tzinfo=timezone.utc) < window.end_at)

    def test_dst_boundary_is_converted_to_canonical_utc(self):
        window = weekend_window(datetime(2026, 10, 22, 8, tzinfo=timezone.utc))
        self.assertEqual(window.start_at, datetime(2026, 10, 23, 9, tzinfo=timezone.utc))
        self.assertEqual(window.end_at, datetime(2026, 10, 25, 22, tzinfo=timezone.utc))


class WeekendRadarSelectionTests(WeekendRadarFixtureMixin, TestCase):
    def test_friday_saturday_sunday_are_eligible_and_outside_days_are_not(self):
        eligible = [
            self.match(0, kickoff=datetime(2026, 9, 4, 9, tzinfo=timezone.utc)),
            self.match(1, kickoff=datetime(2026, 9, 5, 12, tzinfo=timezone.utc)),
            self.match(2, kickoff=datetime(2026, 9, 6, 20, 59, 59, tzinfo=timezone.utc)),
        ]
        self.match(3, kickoff=datetime(2026, 9, 4, 8, 59, 59, tzinfo=timezone.utc))
        self.match(4, kickoff=datetime(2026, 9, 6, 21, tzinfo=timezone.utc))
        selection = self.select()
        self.assertEqual({item.match.pk for item in selection.matches}, {m.pk for m in eligible})

    def test_future_kickoff_and_scheduled_status_are_required(self):
        now = datetime(2026, 9, 5, 10, tzinfo=timezone.utc)
        self.match(0, kickoff=datetime(2026, 9, 5, 9, tzinfo=timezone.utc))
        self.match(1, kickoff=datetime(2026, 9, 5, 12, tzinfo=timezone.utc))
        self.match(2, kickoff=datetime(2026, 9, 5, 13, tzinfo=timezone.utc))
        self.match(3, kickoff=datetime(2026, 9, 6, 14, tzinfo=timezone.utc))
        self.match(4, kickoff=datetime(2026, 9, 6, 15, tzinfo=timezone.utc), status="finished")
        selection = self.select(now=now)
        self.assertEqual(len(selection.matches), 3)
        self.assertTrue(all(item.match.start_timestamp > now for item in selection.matches))

    def test_deterministic_top_five_and_same_input_same_order(self):
        matches = [self.match(index, tournament=index % 3) for index in range(6)]
        first = self.select()
        second = self.select()
        expected = [match.pk for match in matches[:5]]
        self.assertEqual([item.match.pk for item in first.matches], expected)
        self.assertEqual([item.match.pk for item in second.matches], expected)
        self.assertAlmostEqual(sum(SCORE_WEIGHTS.values()), 1.0)

    def test_three_match_minimum_and_fewer_than_three_ineligible(self):
        for index in range(3):
            self.match(index)
        self.assertEqual(len(self.select().matches), 3)
        Match.objects.order_by("id").last().delete()
        self.assertIsNone(self.select())

    def test_duplicate_team_is_never_selected_twice(self):
        shared = self.teams[0]
        first = self.match(0, home=shared, away=self.teams[1])
        duplicate = self.match(1, home=shared, away=self.teams[3])
        self.match(2)
        self.match(3)
        self.match(4)
        selection = self.select()
        ids = [item.match.pk for item in selection.matches]
        self.assertIn(first.pk, ids)
        self.assertNotIn(duplicate.pk, ids)

    def test_tournament_cap_uses_good_alternatives(self):
        league_one = [self.match(index, tournament=0) for index in range(3)]
        league_two = [self.match(index + 3, tournament=1) for index in range(2)]
        league_three = [self.match(5, tournament=2)]
        selection = self.select(
            competition_priorities={
                self.tournaments[0].pk: 1.0,
                self.tournaments[1].pk: 0.5,
                self.tournaments[2].pk: 0.5,
            }
        )
        selected_ids = {item.match.pk for item in selection.matches}
        self.assertEqual(len(selected_ids & {item.pk for item in league_one}), 2)
        self.assertEqual(len(selected_ids & {item.pk for item in league_two}), 2)
        self.assertEqual(len(selected_ids & {item.pk for item in league_three}), 1)

    def test_valid_snapshot_contributes_post_kickoff_excluded_and_missing_supported(self):
        matches = [self.match(index, tournament=index % 3) for index in range(3)]
        valid = self.snapshot(matches[0])
        late = self.snapshot(
            matches[1],
            created_at=matches[1].start_timestamp + timedelta(seconds=1),
        )
        selection = self.select()
        by_id = {item.match.pk: item for item in selection.matches}
        self.assertEqual(by_id[matches[0].pk].prediction_snapshot.pk, valid.pk)
        self.assertGreater(dict(by_id[matches[0].pk].score_factors)["prediction_available"], 0)
        self.assertIsNone(by_id[matches[1].pk].prediction_snapshot)
        self.assertIsNone(by_id[matches[2].pk].prediction_snapshot)
        self.assertIsNotNone(late.pk)

    def test_selection_uses_three_bounded_queries(self):
        for index in range(5):
            self.match(index, tournament=index % 3)
        with CaptureQueriesContext(connection) as queries:
            selection = self.select()
        self.assertEqual(len(selection.matches), 5)
        self.assertEqual(len(queries), 3)


class WeekendRadarGenerationAndFormatTests(WeekendRadarFixtureMixin, TestCase):
    def generated(self, *, with_snapshots=True):
        matches = [self.match(index, tournament=index % 3) for index in range(5)]
        snapshots = []
        if with_snapshots:
            snapshots = [self.snapshot(match, suffix=str(index)) for index, match in enumerate(matches)]
        selection = self.select()
        result = generate_weekend_radar_content(
            selection, now=NOW, asset_root=self.asset_root
        )
        return result, selection, snapshots

    def test_generation_is_idempotent_and_pins_exact_rank_order(self):
        result, selection, snapshots = self.generated()
        repeated = generate_weekend_radar_content(
            selection, now=NOW, asset_root=self.asset_root
        )
        self.assertEqual(result.disposition, GenerationDisposition.CREATED)
        self.assertEqual(repeated.disposition, GenerationDisposition.EXISTING)
        self.assertEqual(result.content_item.pk, repeated.content_item.pk)
        rows = tuple(ordered_match_provenance(result.content_item))
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0].match_id, selection.matches[0].match.pk)
        self.assertEqual([row.position for row in rows], list(range(5)))
        self.assertEqual([row.prediction_snapshot_id for row in rows], [s.pk for s in snapshots])

    def test_content_key_payload_and_provenance_are_deterministic(self):
        result, selection, _ = self.generated()
        item = result.content_item
        self.assertEqual(
            build_weekend_radar_content_key(selection),
            "weekend-radar:2026-09-04:v1",
        )
        self.assertEqual(item.content_key, "weekend-radar:2026-09-04:v1")
        payload_matches = item.structured_payload["weekend_radar"]["matches"]
        rows = tuple(ordered_match_provenance(item))
        self.assertEqual([value["match_id"] for value in payload_matches], [row.match_id for row in rows])
        self.assertEqual([value["rank"] for value in payload_matches], [1, 2, 3, 4, 5])
        self.assertTrue(all("ranking_factors" in value for value in payload_matches))

    def test_payload_validation_scene_countdown_and_narration_are_deterministic(self):
        result, _, _ = self.generated()
        content = validate_content_item(result.content_item)
        first_timeline = build_timeline(content)
        second_timeline = build_timeline(content)
        self.assertEqual(first_timeline, second_timeline)
        self.assertEqual(
            [scene.key for scene in first_timeline.scenes],
            [
                "brand-intro", "weekend-intro", "weekend-match-5",
                "weekend-match-4", "weekend-match-3", "weekend-match-2",
                "weekend-match-1", "cta",
            ],
        )
        self.assertEqual(first_timeline.duration_ms, 26_000)
        first_plan = build_narration_plan(
            result.content_item, content, first_timeline,
            presentation_timezone="Europe/Kyiv",
        )
        second_plan = build_narration_plan(
            result.content_item, content, second_timeline,
            presentation_timezone="Europe/Kyiv",
        )
        self.assertEqual(first_plan, second_plan)
        self.assertEqual([cue.scene_key for cue in first_plan.cues][1:6], [
            "weekend-match-5", "weekend-match-4", "weekend-match-3",
            "weekend-match-2", "weekend-match-1",
        ])
        self.assertEqual(first_plan.cues[0].text, "Top five.")
        self.assertEqual(first_plan.cues[0].caption_text, "5 MATCHES TO WATCH")
        self.assertEqual(first_plan.cues[-1].text, "More in Magicscore.")
        self.assertEqual(
            first_plan.cues[-1].caption_text,
            result.content_item.structured_payload["cta"]["text"],
        )
        self.assertTrue(all(
            cue.text.startswith(f"Number {rank}.")
            for cue, rank in zip(first_plan.cues[1:6], ("five", "four", "three", "two", "one"))
        ))
        self.assertNotIn("percent", first_plan.cues[1].text.lower())
        self.assertIn("percent", first_plan.cues[-2].text.lower())

    def test_payload_provenance_and_signal_mismatch_fail_controlled(self):
        result, _, _ = self.generated()
        item = result.content_item
        changed = deepcopy(item.structured_payload)
        changed["weekend_radar"]["matches"][0]["match_id"] += 999
        item.structured_payload = changed
        item.save()
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_malformed_namespace_fails_controlled(self):
        result, _, _ = self.generated()
        item = result.content_item
        changed = deepcopy(item.structured_payload)
        changed["weekend_radar"]["matches"] = changed["weekend_radar"]["matches"][:2]
        item.structured_payload = changed
        item.save()
        with self.assertRaises(RenderInputError):
            validate_content_item(item)

    def test_existing_render_boundary_rejects_provenance_mutation(self):
        result, selection, _ = self.generated()
        item = result.content_item
        ContentRender.objects.create(
            render_key="weekend-boundary",
            content_item=item,
            status=ContentRender.Status.FAILED,
        )
        entries = [
            MatchProvenanceInput(candidate.match, candidate.prediction_snapshot)
            for candidate in reversed(selection.matches)
        ]
        with self.assertRaises(ValidationError):
            attach_match_provenance(
                item, entries, require_pre_kickoff_snapshot=True
            )

    def test_format_presentation_music_slot_and_safe_fixture_frames(self):
        result, _, _ = self.generated()
        item = result.content_item
        content = validate_content_item(item)
        timeline = build_timeline(content)
        profile = get_presentation_profile("weekend_radar")
        self.assertIn("weekend_radar", registered_content_formats())
        self.assertEqual(get_content_format("weekend_radar").display_name, "Weekend Radar")
        self.assertEqual(profile.visual.key, "weekend_guide")
        self.assertEqual(profile.motion.key, "fixture_card_stack")
        self.assertEqual(profile.music.asset_key, "weekend-radar-stock-v1")
        with self.assertRaises(StockMusicError):
            StockMusicRegistry(()).get_approved(
                profile.music, content_type="weekend_radar"
            )
        crest_rows = {
            row.team_id: row
            for row in TeamCrestAsset.objects.filter(team__in=self.teams[:10])
        }
        assets = tuple(
            (
                team.pk,
                RenderCrestAsset(
                    self.asset_root / crest_rows[team.pk].artifact_path,
                    crest_rows[team.pk].artifact_sha256,
                ),
            )
            for team in self.teams[:10]
        )
        bundle = RenderAssetBundle(assets[0][1], assets[1][1], assets)
        renderer = FrameRenderer(assets=bundle, presentation_profile=profile)
        fixture_scenes = [
            scene for scene in timeline.scenes
            if scene.key.startswith("weekend-match-")
        ]
        self.assertEqual(len(fixture_scenes), 5)
        for scene in fixture_scenes:
            output = self.root / f"{scene.key}.png"
            renderer.render(scene, motion_state(scene, 2200, motion_profile=profile.motion), output)
            with Image.open(output) as frame:
                self.assertEqual(frame.size, (1080, 1920))
            self.assertIsNotNone(scene.home_team_id)
            self.assertIsNotNone(scene.away_team_id)

    def test_render_fails_controlled_when_any_selected_crest_is_missing(self):
        result, selection, _ = self.generated(with_snapshots=False)
        missing_team = selection.matches[-1].match.away_team
        crest = TeamCrestAsset.objects.get(team=missing_team)
        (self.asset_root / crest.artifact_path).unlink()
        with self.assertRaisesRegex(RenderError, "MissingTeamCrest") as raised:
            render_vertical_video(
                result.content_item,
                render_key="weekend-missing-crest",
                artifact_root=self.root,
                asset_root=self.asset_root,
            )
        self.assertEqual(raised.exception.render.status, ContentRender.Status.FAILED)

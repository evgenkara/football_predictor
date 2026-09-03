"""Safe deterministic coverage for FC-007B.3D Round in 60."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile

from django.test import TestCase, override_settings
from PIL import Image

from content_engine.assets.resolver import resolve_team_crest_set
from content_engine.assets.service import register_team_crest
from content_engine.audio.narration import build_narration_plan
from content_engine.audio.captions import wrap_caption
from content_engine.audio.stock import StockMusicError, StockMusicRegistry
from content_engine.formats import get_content_format, registered_content_formats
from content_engine.generation import (
    build_round_in_60_content_key,
    generate_round_in_60_content,
)
from content_engine.generation.models import GenerationDisposition, StaleOpportunity
from content_engine.models import ContentItem
from content_engine.opportunities import select_round_in_60
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.frames import render_scene_frame
from content_engine.rendering.models import SceneType
from content_engine.rendering.motion import motion_state
from content_engine.rendering.renderer import RenderError, render_vertical_video
from content_engine.rendering.scenes import build_timeline
from content_engine.rendering.validation import RenderInputError, validate_content_item
from content_engine.services.provenance import ordered_match_provenance
from football.models import Match, Season, Team, Tournament


KICKOFF = datetime(2026, 8, 22, 14, 0, tzinfo=timezone.utc)
SCORELINES = (
    (4, 0),
    (3, 3),
    (2, 1),
    (0, 2),
    (1, 1),
    (3, 1),
    (0, 1),
    (2, 2),
    (1, 0),
)


class RoundIn60FixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.tournament = Tournament.objects.create(
            name="Premier Demo League",
            country_code="GB",
        )
        cls.season = Season.objects.create(
            tournament=cls.tournament,
            name="2026/27",
        )
        cls.teams = [
            Team.objects.create(name=f"Demo Team {index + 1}")
            for index in range(20)
        ]

    def setUp(self):
        super().setUp()
        setting = override_settings(
            ROUND_IN_60_TOURNAMENT_ALLOWLIST=(self.tournament.pk,)
        )
        setting.enable()
        self.addCleanup(setting.disable)

    def create_round(self, *, scorelines=SCORELINES, postponed=False):
        matches = []
        for index, (home_score, away_score) in enumerate(scorelines):
            matches.append(
                Match.objects.create(
                    home_team=self.teams[index * 2],
                    away_team=self.teams[index * 2 + 1],
                    tournament=self.tournament,
                    season=self.season,
                    start_timestamp=KICKOFF + timedelta(hours=index),
                    status="finished",
                    home_score=home_score,
                    away_score=away_score,
                    round_number=7,
                )
            )
        if postponed:
            index = len(scorelines)
            matches.append(
                Match.objects.create(
                    home_team=self.teams[index * 2],
                    away_team=self.teams[index * 2 + 1],
                    tournament=self.tournament,
                    season=self.season,
                    start_timestamp=KICKOFF + timedelta(days=1),
                    status="postponed",
                    round_number=7,
                )
            )
        return tuple(matches)

    def select(self):
        return select_round_in_60(
            tournament=self.tournament,
            season=self.season,
            round_number=7,
        )

    def generated(self, *, postponed=True):
        self.create_round(postponed=postponed)
        selection = self.select()
        return generate_round_in_60_content(selection), selection

    def register_crests(self, asset_root, team_ids):
        source = Path(asset_root) / "crest-source.png"
        Image.new("RGBA", (80, 96), (35, 180, 105, 255)).save(source)
        for team in Team.objects.filter(pk__in=team_ids):
            register_team_crest(
                team=team,
                source_path=source,
                source_name="round-in-60-test",
                source_reference="synthetic local crest",
                usage_approved=True,
                asset_root=asset_root,
            )


class RoundIn60EligibilityTests(RoundIn60FixtureMixin, TestCase):
    def test_allowlisted_closed_valid_round_with_results_is_eligible(self):
        self.create_round(postponed=True)

        selection = self.select()

        self.assertIsNotNone(selection)
        self.assertTrue(selection.facts.closed)
        self.assertTrue(selection.facts.data_quality_valid)
        self.assertEqual(selection.facts.result_match_count, 9)
        self.assertEqual(selection.facts.postponed_count, 1)

    def test_identical_non_allowlisted_tournament_is_ineligible(self):
        other = Tournament.objects.create(name="Reviewed Other League")
        self.create_round()

        with self.settings(ROUND_IN_60_TOURNAMENT_ALLOWLIST=(other.pk,)):
            self.assertIsNone(self.select())

    def test_empty_allowlist_fails_closed(self):
        self.create_round()

        with self.settings(ROUND_IN_60_TOURNAMENT_ALLOWLIST=()):
            self.assertIsNone(self.select())

    def test_provider_id_does_not_satisfy_canonical_allowlist(self):
        provider_id = 9_876_543
        self.tournament.sofascore_id = provider_id
        self.tournament.save(update_fields=("sofascore_id",))
        self.create_round()

        with self.settings(ROUND_IN_60_TOURNAMENT_ALLOWLIST=(provider_id,)):
            self.assertIsNone(self.select())

    def test_open_round_is_rejected(self):
        self.create_round(scorelines=SCORELINES[:2])
        Match.objects.create(
            home_team=self.teams[4],
            away_team=self.teams[5],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=KICKOFF + timedelta(hours=3),
            status="scheduled",
            round_number=7,
        )

        self.assertIsNone(self.select())

    def test_data_quality_invalid_round_is_rejected(self):
        repeated = self.teams[0]
        Match.objects.create(
            home_team=repeated,
            away_team=self.teams[1],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=KICKOFF,
            status="finished",
            home_score=2,
            away_score=0,
            round_number=7,
        )
        Match.objects.create(
            home_team=self.teams[2],
            away_team=repeated,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=KICKOFF + timedelta(hours=1),
            status="finished",
            home_score=1,
            away_score=1,
            round_number=7,
        )

        self.assertIsNone(self.select())

    def test_closed_round_without_results_is_rejected(self):
        Match.objects.create(
            home_team=self.teams[0],
            away_team=self.teams[1],
            tournament=self.tournament,
            season=self.season,
            start_timestamp=KICKOFF,
            status="postponed",
            round_number=7,
        )

        self.assertIsNone(self.select())


class RoundIn60GenerationTests(RoundIn60FixtureMixin, TestCase):
    def test_generation_revalidates_allowlist_through_selector(self):
        self.create_round()
        selection = self.select()

        with self.settings(ROUND_IN_60_TOURNAMENT_ALLOWLIST=()):
            with self.assertRaises(StaleOpportunity):
                generate_round_in_60_content(selection)

    def test_content_key_is_canonical_and_generation_is_idempotent(self):
        result, selection = self.generated()
        repeated = generate_round_in_60_content(selection)

        self.assertEqual(
            build_round_in_60_content_key(selection),
            f"round-in-60:t{self.tournament.pk}:s{self.season.pk}:r7:v1",
        )
        self.assertEqual(result.disposition, GenerationDisposition.CREATED)
        self.assertEqual(repeated.disposition, GenerationDisposition.EXISTING)
        self.assertEqual(result.content_item.pk, repeated.content_item.pk)

    def test_payload_mirrors_authoritative_round_facts(self):
        result, selection = self.generated()
        data = result.content_item.structured_payload["round_in_60"]
        facts = selection.facts

        for name in (
            "persisted_member_count",
            "result_match_count",
            "postponed_count",
            "cancelled_count",
            "abandoned_count",
            "awarded_count",
            "walkover_count",
            "total_goals",
            "home_wins",
            "away_wins",
            "draws",
            "clean_sheet_wins",
        ):
            self.assertEqual(data[name], getattr(facts, name))
        self.assertEqual(data["tournament"]["id"], facts.tournament_id)
        self.assertEqual(data["season"]["id"], facts.season_id)
        self.assertEqual(data["round_number"], facts.round_number)
        self.assertEqual(
            [value["match_id"] for value in data["result_matches"]],
            [value.match_id for value in facts.result_matches],
        )
        self.assertEqual(
            data["highest_scoring_match"]["match_id"],
            facts.highest_scoring_match.match_id,
        )
        self.assertEqual(
            data["biggest_winning_margin"]["match_id"],
            facts.biggest_winning_margin.match_id,
        )
        self.assertEqual(
            data["highest_scoring_draw"]["match_id"],
            facts.highest_scoring_draw.match_id,
        )
        self.assertEqual(
            data["most_goals_by_one_team_match"]["match_id"],
            facts.most_goals_by_one_team_match.match_id,
        )

    def test_all_draw_round_has_no_winning_margin_highlight(self):
        self.create_round(scorelines=((1, 1), (2, 2), (0, 0)))

        selection = self.select()
        result = generate_round_in_60_content(selection)
        data = result.content_item.structured_payload["round_in_60"]

        self.assertIsNone(selection.facts.biggest_winning_margin)
        self.assertIsNone(data["biggest_winning_margin"])
        self.assertNotIn("biggest winning margin", result.content_item.script_text.lower())
        content = validate_content_item(result.content_item)
        highlights = [
            scene
            for scene in build_timeline(content).scenes
            if scene.scene_type == SceneType.ROUND_HIGHLIGHT
        ]
        self.assertEqual(len(highlights), 1)
        self.assertEqual(highlights[0].key, "highest-scoring")

    def test_all_results_have_ordered_match_only_provenance(self):
        result, selection = self.generated()

        rows = tuple(ordered_match_provenance(result.content_item))

        self.assertEqual(
            [row.match_id for row in rows],
            [fact.match_id for fact in selection.facts.result_matches],
        )
        self.assertEqual([row.position for row in rows], list(range(9)))
        self.assertTrue(all(row.prediction_snapshot_id is None for row in rows))
        self.assertIsNone(result.content_item.prediction_snapshot_id)

    def test_format_registry_has_sixth_final_identity(self):
        definition = get_content_format("round_in_60")
        profile = get_presentation_profile("round_in_60")

        self.assertIn("round_in_60", registered_content_formats())
        self.assertEqual(definition.display_name, "Round in 60")
        self.assertEqual(definition.lifecycle, "post_match")
        self.assertEqual(profile.visual.key, "round_recap")
        self.assertEqual(profile.motion.key, "scoreboard_roll")
        self.assertEqual(profile.music.asset_key, "round-in-60-stock-v1")

    def test_unpopulated_production_music_slot_fails_closed(self):
        profile = get_presentation_profile("round_in_60")

        with self.assertRaisesRegex(StockMusicError, "not populated exactly once"):
            StockMusicRegistry(()).get_approved(
                profile.music,
                content_type="round_in_60",
            )


class RoundIn60PresentationTests(RoundIn60FixtureMixin, TestCase):
    def test_narration_and_scenes_are_deterministic_and_conservatively_sized(self):
        result, _selection = self.generated()
        content = validate_content_item(result.content_item)
        first_timeline = build_timeline(content)
        second_timeline = build_timeline(content)

        self.assertEqual(first_timeline, second_timeline)
        self.assertEqual(first_timeline.duration_ms, 39_500)
        self.assertEqual(
            [scene.scene_type for scene in first_timeline.scenes],
            [
                SceneType.BRAND_INTRO,
                SceneType.ROUND_TITLE,
                SceneType.ROUND_NUMBERS,
                SceneType.ROUND_RESULTS,
                SceneType.ROUND_RESULTS,
                SceneType.ROUND_HIGHLIGHT,
                SceneType.ROUND_HIGHLIGHT,
                SceneType.ROUND_SUMMARY,
                SceneType.CTA,
            ],
        )
        first_plan = build_narration_plan(
            result.content_item,
            content,
            first_timeline,
            presentation_timezone="Europe/Kyiv",
        )
        second_plan = build_narration_plan(
            result.content_item,
            content,
            second_timeline,
            presentation_timezone="Europe/Kyiv",
        )
        self.assertEqual(first_plan, second_plan)
        self.assertEqual(
            [cue.scene_key for cue in first_plan.cues],
            [
                "round-title",
                "round-numbers",
                "biggest-margin",
                "highest-scoring",
                "round-summary",
                "cta",
            ],
        )
        self.assertTrue(
            all(
                len(cue.text.split()) / (cue.max_audio_duration_ms / 1000) < 3
                for cue in first_plan.cues
            )
        )
        self.assertTrue(all(wrap_caption(cue.caption_text) for cue in first_plan.cues))
        script = result.content_item.script_text.lower()
        for forbidden in ("standings", "table", "title race", "relegation", "upset", "prediction"):
            self.assertNotIn(forbidden, script)

    def test_result_boards_contain_every_result_in_canonical_order(self):
        result, selection = self.generated()
        content = validate_content_item(result.content_item)
        boards = tuple(
            scene
            for scene in build_timeline(content).scenes
            if scene.scene_type == SceneType.ROUND_RESULTS
        )

        self.assertEqual([len(scene.result_rows) for scene in boards], [5, 4])
        self.assertEqual(
            [row.match_id for scene in boards for row in scene.result_rows],
            [fact.match_id for fact in selection.facts.result_matches],
        )
        self.assertTrue(all(len(scene.result_rows) <= 5 for scene in boards))

    def test_aggregate_scene_displays_authoritative_counts(self):
        result, selection = self.generated()
        content = validate_content_item(result.content_item)
        numbers = next(
            scene
            for scene in build_timeline(content).scenes
            if scene.scene_type == SceneType.ROUND_NUMBERS
        )

        self.assertEqual(numbers.total_goals, selection.facts.total_goals)
        self.assertEqual(numbers.home_wins, selection.facts.home_wins)
        self.assertEqual(numbers.away_wins, selection.facts.away_wins)
        self.assertEqual(numbers.draws, selection.facts.draws)

    def test_result_board_renders_inside_shared_vertical_canvas(self):
        result, _selection = self.generated(postponed=False)
        content = validate_content_item(result.content_item)
        board = next(
            scene
            for scene in build_timeline(content).scenes
            if scene.scene_type == SceneType.ROUND_RESULTS
        )
        profile = get_presentation_profile("round_in_60")
        team_ids = tuple(
            team_id
            for row in content.format_data.result_matches
            for team_id in (row.home_team_id, row.away_team_id)
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.register_crests(root, team_ids)
            assets = resolve_team_crest_set(team_ids, asset_root=root)
            output = root / "result-board.png"
            render_scene_frame(
                board,
                output,
                state=motion_state(board, 3000, motion_profile=profile.motion),
                assets=assets,
                presentation_profile=profile,
            )
            with Image.open(output) as image:
                self.assertEqual(image.size, (1080, 1920))
                self.assertGreater(len(image.getcolors(maxcolors=2_000_000)), 20)

    def test_missing_crest_is_a_controlled_render_failure(self):
        result, _selection = self.generated(postponed=False)

        with self.assertRaisesRegex(RenderError, "MissingTeamCrest"):
            render_vertical_video(
                result.content_item,
                render_key="round-in-60:missing-crest",
            )

    def test_malformed_payload_is_a_controlled_validation_failure(self):
        result, _selection = self.generated()
        item = result.content_item
        changed = deepcopy(item.structured_payload)
        changed["round_in_60"]["total_goals"] += 1
        item.structured_payload = changed
        item.save()

        with self.assertRaises(RenderInputError):
            validate_content_item(item)

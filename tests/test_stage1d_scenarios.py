"""Stage 1D storyboards: pure unit tests, no DB/network/output artifacts."""

from datetime import datetime, timedelta, timezone
import tempfile
from pathlib import Path
import unittest

from football.stage1d_baseline import (
    REFERENCE_MP4_SHA256, REFERENCE_MP4_BYTES,
    inspect_original_source, recover_source,
)
from football.stage1d_scenarios import (
    FixtureFacts, Frozen1X2, LastMatches, VerifiedMatchStats,
    build_match_day, build_team_battle, build_final_whistle,
)
from football.stage1d_tournaments import competition_tier, parse_explicit_ids


KICKOFF = datetime(2026, 11, 21, 17, 30, tzinfo=timezone.utc)


def fixture(status="upcoming", score=None):
    return FixtureFacts(
        match_id=91234, tournament_id=39, tournament_name="Premier League",
        home_team_id=100, away_team_id=200,
        home_team="Команда Севера", away_team="Команда Юга",
        kickoff=KICKOFF, status=status,
        home_score=score[0] if score else None,
        away_score=score[1] if score else None,
    )


def frozen(**kw):
    opts = dict(
        snapshot_id=991, model_version="tested-model",
        generated_at=KICKOFF - timedelta(hours=4),
        data_cutoff=KICKOFF - timedelta(hours=5),
        fit_cutoff=KICKOFF - timedelta(days=30), kickoff=KICKOFF,
        p_home=0.81, p_draw=0.10, p_away=0.09,
    )
    opts.update(kw)
    return Frozen1X2(**opts)


def form(team_id, offset):
    return LastMatches(team_id=team_id, source_match_ids=tuple(
        offset + i for i in range(5)
    ), points=10 if team_id == 100 else 4,
        goals_for=9 if team_id == 100 else 3,
        goals_against=4 if team_id == 100 else 7)


class Stage1DStoriesTests(unittest.TestCase):
    def test_match_day_rich_only_and_original_visual_locked(self):
        s = build_match_day(
            fixture(), frozen(), home_form=form(100, 1), away_form=form(200, 100),
        )
        output = s.manifest()
        self.assertEqual(output["duration_seconds"], 25)
        self.assertEqual(output["visual_template"], "magicscore-stage1d-living-hold")
        self.assertTrue(output["visual_baseline_immutable"])
        self.assertFalse(output["publication_eligible"])
        self.assertEqual(len(output["scenes"]), 6)
        self.assertEqual(output["provenance"]["prediction_snapshot_id"], 991)
        self.assertIn("81% · 10% · 9%", output["scenes"][2]["screen"])
        self.assertEqual(output["scenes"][3]["visual_role"], "stage1d_comparison")
        self.assertIn("Очки за игру", output["scenes"][3]["screen"])
        self.assertEqual(sum(scene["duration_seconds"] for scene in output["scenes"]), 25)

    def test_match_day_refuses_duplicated_probability_filler(self):
        with self.assertRaisesRegex(ValueError, "verified form"):
            build_match_day(fixture(), frozen())

    def test_battle_has_two_real_form_windows(self):
        s = build_team_battle(fixture(), form(100, 1), form(200, 101))
        self.assertEqual(s.manifest()["duration_seconds"], 26)
        self.assertEqual(s.scenes[3].visual_role, "stage1d_comparison_bar")
        self.assertEqual(len(s.provenance["home_form"]["source_match_ids"]), 5)
        self.assertIn("Голы", s.scenes[4].heading)
        with self.assertRaises(ValueError):
            build_team_battle(fixture(), form(200, 1), form(100, 101))

    def test_verified_result_has_shots_and_real_snapshot(self):
        stats = VerifiedMatchStats(
            match_id=91234, stats_row_id=314, provider="api_football",
            home_shots_on_goal=7, away_shots_on_goal=4,
            home_xg=1.88, away_xg=0.71,
        )
        s = build_final_whistle(fixture("finished", (2, 1)), frozen=frozen(), stats=stats)
        self.assertEqual(s.manifest()["duration_seconds"], 24)
        self.assertIn("7 — 4", s.scenes[4].screen)
        self.assertEqual(s.provenance["match_statistics"]["stats_row_id"], 314)
        self.assertEqual(s.scenes[3].visual_role, "stage1d_three_way_bar")
        self.assertIn("2:1", s.scenes[2].screen)

    def test_frozen_prediction_comparison_when_stats_absent(self):
        s = build_final_whistle(fixture("finished", (0, 2)), frozen=frozen())
        self.assertIn("не совпал", s.scenes[4].narration)
        self.assertEqual(s.manifest()["duration_seconds"], 24)
        with self.assertRaises(ValueError):
            build_final_whistle(fixture("finished", (0, 2)))

    def test_causality_and_facts_fail_closed(self):
        with self.assertRaises(ValueError):
            frozen(generated_at=KICKOFF + timedelta(seconds=1))
        with self.assertRaises(ValueError):
            frozen(p_home=1.1, p_draw=-0.2)
        with self.assertRaises(ValueError):
            frozen(p_home=0.3, p_draw=0.3, p_away=0.3)
        with self.assertRaises(ValueError):
            VerifiedMatchStats(
                match_id=91234, stats_row_id=99, provider="api_football",
                home_shots_on_goal=7, away_shots_on_goal=None,
            )
        with self.assertRaises(ValueError):
            build_final_whistle(fixture("upcoming", (1, 1)), frozen=frozen())


class Stage1DBaselineTests(unittest.TestCase):
    def test_approved_reference_identity_is_pinned(self):
        self.assertEqual(REFERENCE_MP4_BYTES, 1269230)
        self.assertEqual(REFERENCE_MP4_SHA256,
                         "c24b0b0df9c10e92f10ca687ee771ce4b65318576d4848f31b9d6871f06c79b4")

    def test_recovery_copies_byte_identical_source_and_refuses_overwrite(self):
        functions = (
            "render_frame", "hold_cycle", "draw_specular_card_glint",
            "draw_bar_glint", "draw_corner_shimmer", "draw_living_hold_effects",
        )
        raw = "MOTION_DURATION = 12.5\nFINAL_HOLD_DURATION = 5.0\n"
        raw += "".join("def " + name + "():\n    pass\n" for name in functions)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = root / "source.py"
            original.write_text(raw, encoding="utf-8")
            target = root / "archive" / "original.py"
            verified = inspect_original_source(original)
            self.assertEqual(len(verified["source_functions_verified"]), 6)
            copy = recover_source(original, destination=target)
            self.assertEqual(copy["source_sha256"], verified["source_sha256"])
            self.assertEqual(recover_source(original, destination=target)["disposition"],
                             "already_verified")
            target.write_text(raw + "\n# unexpected mutation\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                recover_source(original, destination=target)


class TournamentPolicyTests(unittest.TestCase):
    def test_whitelist_uses_country_and_exact_name(self):
        self.assertEqual(competition_tier("Premier League", "ENG"), "A")
        self.assertEqual(competition_tier("Serie A", "ITA"), "A")
        self.assertIsNone(competition_tier("Premier League U19", "ENG"))
        self.assertIsNone(competition_tier("Premier League", "IDN"))
        self.assertIsNone(competition_tier("Serie B", "ITA"))
        self.assertEqual(parse_explicit_ids("A:10,11;B:12"), {10: "A", 11: "A", 12: "B"})


if __name__ == "__main__":
    unittest.main()

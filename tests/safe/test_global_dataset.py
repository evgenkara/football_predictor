"""ML-002: synthetic SQLite only; no provider clients or production DB."""
import csv
import hashlib
import inspect
import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import SimpleTestCase, TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from football.models import ExternalMatchId, Match, MatchStatistics, RawMatchData, Season, Team, Tournament
from football.services.elo import EloTracker
from football.services.features import TeamFeatureBuilder
from football.services.match_features import MatchFeatureBuilder
from football.services.point_in_time import FEATURE_COLUMNS, STATS, PointInTimeState
from predictions.services.dataset import DatasetBuilder
from predictions.services.global_dataset import (
    COLUMNS, METADATA_COLUMNS, SCHEMA_VERSION, TARGET_COLUMNS, GlobalDatasetBuilder, targets,
)


class GlobalDatasetTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        assert settings.SETTINGS_MODULE == "config.settings_test"
        assert connection.vendor == "sqlite"
        cls.home = Team.objects.create(name="Home")
        cls.away = Team.objects.create(name="Away")
        cls.third = Team.objects.create(name="Third")
        cls.tournament = Tournament.objects.create(name="League")
        cls.season = Season.objects.create(name="2024", tournament=cls.tournament)
        cls.kickoff = datetime(2024, 1, 1, tzinfo=timezone.utc)

    def match(self, day=0, provider="api_football", **kwargs):
        fields = dict(home_team=self.home, away_team=self.away, tournament=self.tournament,
                      season=self.season, start_timestamp=self.kickoff + timedelta(days=day),
                      status="finished", home_score=2, away_score=1)
        fields.update(kwargs)
        match = Match.objects.create(**fields)
        if provider:
            ExternalMatchId.objects.create(match=match, provider=provider, external_id=str(match.pk))
        return match

    def stats(self, match, provider="api_football", **values):
        raw = RawMatchData.objects.create(match=match, provider=provider, data_type="statistics", data={"never_read": 999})
        return MatchStatistics.objects.create(match=match, provider=provider, raw_source=raw, **values)

    def rows(self, **kwargs):
        kwargs.setdefault("all_matches", True)
        return list(GlobalDatasetBuilder(**kwargs).iter_rows())

    def test_canonical_inclusion_and_duplicate_alias_identity(self):
        match = self.match()
        self.match(1, provider="sofascore", sofascore_id=99)
        self.match(2, provider=None)
        ExternalMatchId.objects.create(match=match, provider="api_football", external_id="alias")
        rows = self.rows(batch_size=1)
        self.assertEqual([row["match_id"] for row in rows], [match.pk])
        self.assertEqual(rows[0]["api_football_fixture_id"], str(match.pk))
        self.assertEqual(rows[0]["tournament_id"], self.tournament.pk)
        self.assertEqual(rows[0]["season_id"], self.season.pk)
        self.assertFalse(any("sofascore" in column for column in rows[0]))

    def test_core_eligibility(self):
        valid = self.match()
        self.match(status="notstarted")
        self.match(home_score=None)
        self.match(away_score=None)
        self.match(away_team=self.home)
        self.match(home_score=-1)
        other = Tournament.objects.create(name="Other")
        self.match(tournament=other)
        self.assertEqual([r["match_id"] for r in self.rows()], [valid.pk])

    def test_cold_start_optional_enrichment(self):
        self.match()
        self.match(1)
        builder = GlobalDatasetBuilder(all_matches=True)
        rows = list(builder.iter_rows())
        first, second = rows
        self.assertEqual(first["home_prior_matches"], 0)
        self.assertIsNone(first["home_days_since_previous_match"])
        self.assertIsNone(first["home_overall_last_5_points_per_match"])
        self.assertEqual(second["home_prior_matches"], 1)
        self.assertEqual(second["home_days_since_previous_match"], 1)
        for name in (*STATS, "xg"):
            self.assertIsNone(second[f"home_overall_last_20_{name}_avg"])
            self.assertEqual(second[f"home_overall_last_20_{name}_count"], 0)
        self.assertEqual(builder.report["cold_start_rows"], 2)
        self.assertEqual(builder.report["rows_with_stats_history"], 0)
        self.assertEqual(builder.report["rows_with_xg_history"], 0)

    def test_same_timestamp_across_batches_and_pre_update_elo(self):
        first = self.match()
        self.stats(first, home_shots=12, home_xg=1.5)
        self.match(away_team=self.third, home_score=0, away_score=5)
        self.match(1)
        rows = self.rows(batch_size=1)
        for row in rows[:2]:
            self.assertEqual(row["home_prior_matches"], 0)
            self.assertEqual(row["elo_home"], 1500)
            self.assertEqual(row["home_overall_last_5_shots_count"], 0)
        self.assertEqual(rows[2]["home_prior_matches"], 2)
        tracker = EloTracker()
        expected_delta = tracker.k_factor * (1 - 2 * tracker.expected_home(self.home.pk, self.away.pk))
        self.assertAlmostEqual(rows[2]["elo_home"], 1500 + expected_delta)
        self.assertEqual(rows[2]["home_overall_last_5_shots_avg"], 12)
        self.assertEqual(rows[2]["home_overall_last_5_xg_count"], 1)

    def test_single_match_elo_matches_existing_tracker(self):
        first = self.match()
        self.match(1)
        tracker = EloTracker()
        tracker.update(first)
        rows = self.rows()
        for name, value in tracker.features(self.home.pk, self.away.pk).items():
            self.assertEqual(rows[1][name], value)

    def test_target_result_and_statistics_do_not_change_target_features(self):
        self.match()
        target = self.match(1)
        self.stats(target, home_shots=999, away_xg=999)
        before = self.rows()[-1]
        Match.objects.filter(pk=target.pk).update(home_score=15, away_score=0)
        MatchStatistics.objects.filter(match=target).update(home_shots=0, away_xg=0)
        after = self.rows()[-1]
        self.assertEqual({k: before[k] for k in FEATURE_COLUMNS}, {k: after[k] for k in FEATURE_COLUMNS})
        self.assertNotEqual(before["target_home_goals"], after["target_home_goals"])
        self.assertEqual(list(inspect.signature(PointInTimeState.features).parameters),
                         ["self", "home_id", "away_id", "kickoff"])

    def test_provider_selected_for_all_supported_fields(self):
        first = self.match()
        api = {f"{side}_{name}": index for side in ("home", "away")
               for index, name in enumerate((*STATS, "xg"))}
        self.stats(first, **api)
        self.stats(first, provider="sofascore", home_shots=999, home_xg=999)
        second = self.match(1)
        self.stats(second, provider="sofascore", home_shots=888, home_xg=888)
        self.match(2)
        row = self.rows()[-1]
        for index, name in enumerate((*STATS, "xg")):
            self.assertEqual(row[f"home_overall_last_5_{name}_avg"], index)
            self.assertEqual(row[f"home_overall_last_5_{name}_count"], 1)
        self.assertEqual(row["home_overall_last_5_matches"], 2)

    def test_partial_xg_zero_and_venue_orientation(self):
        first = self.match(home_team=self.away, away_team=self.home)
        self.stats(first, home_xg=None, away_xg=0, home_shots=4, away_shots=0)
        self.match(1)
        row = self.rows()[-1]
        self.assertEqual(row["home_overall_last_5_xg_avg"], 0)
        self.assertEqual(row["home_overall_last_5_xg_count"], 1)
        self.assertEqual(row["home_overall_last_5_shots_avg"], 0)
        self.assertEqual(row["away_overall_last_5_xg_count"], 0)
        self.assertEqual(row["home_venue_last_5_matches"], 0)
        self.assertEqual(row["away_venue_last_5_matches"], 0)

    def test_windows_and_bounded_storage(self):
        for day in range(26):
            self.match(day, home_score=day, away_score=0)
        builder = GlobalDatasetBuilder(all_matches=True, batch_size=4)
        rows = list(builder.iter_rows())
        row = rows[-1]
        self.assertEqual(row["home_prior_matches"], 25)
        for window in (5, 10, 20):
            self.assertEqual(row[f"home_overall_last_{window}_matches"], window)
            self.assertEqual(row[f"home_overall_last_{window}_goals_for_avg"], sum(range(25-window, 25))/window)
            self.assertEqual(row[f"home_venue_last_{window}_matches"], window)
            self.assertEqual(row[f"home_overall_last_{window}_points_per_match"], 3)
            self.assertEqual(row[f"away_overall_last_{window}_failed_to_score_rate"], 1)
        for state in (*builder.state.teams.values(), *builder.state.pending.values()):
            for scope in ("overall", "home", "away"):
                self.assertLessEqual(len(getattr(state, scope)), 20)
                self.assertEqual(getattr(state, scope).maxlen, 20)

    def test_venue_history_survives_overall_eviction(self):
        self.match(home_score=7)
        for day in range(1, 23):
            self.match(day, home_team=self.away, away_team=self.home)
        self.match(23)
        row = self.rows()[-1]
        self.assertEqual(row["home_venue_last_20_matches"], 1)
        self.assertEqual(row["home_venue_last_20_goals_for_avg"], 7)
        self.assertEqual(row["home_overall_last_20_goals_for_avg"], 1)

    def test_canonical_history_across_providers_without_stats_fallback(self):
        prior = self.match(-1, provider="sofascore")
        self.stats(prior, provider="sofascore", home_shots=999)
        target = self.match()
        rows = self.rows()
        self.assertEqual([r["match_id"] for r in rows], [target.pk])
        self.assertEqual(rows[0]["home_prior_matches"], 1)
        self.assertEqual(rows[0]["home_overall_last_5_shots_count"], 0)

    def test_date_and_canonical_filters_only_restrict_targets(self):
        cup = Tournament.objects.create(name="Cup")
        cup_season = Season.objects.create(name="2023", tournament=cup)
        self.match(-1, tournament=cup, season=cup_season)
        target = self.match(1)
        self.match(2)
        rows = self.rows(date_from=date(2024, 1, 2), date_to=date(2024, 1, 2),
                         tournament_id=self.tournament.pk, season_id=self.season.pk)
        self.assertEqual([r["match_id"] for r in rows], [target.pk])
        self.assertEqual(rows[0]["home_prior_matches"], 1)
        self.assertEqual(rows[0]["home_days_since_previous_match"], 2)
        self.assertNotEqual(rows[0]["elo_home"], 1500)

    def test_ordering_and_limit(self):
        late = self.match(2)
        early = self.match()
        middle = self.match(1)
        self.assertEqual([r["match_id"] for r in self.rows(batch_size=1)], [early.pk, middle.pk, late.pk])
        self.assertEqual(len(self.rows(limit=2)), 2)

    def test_queries_scale_by_batch_and_do_not_read_raw_data(self):
        for day in range(12):
            self.match(day)
        with CaptureQueriesContext(connection) as queries:
            rows = self.rows(batch_size=5)
        self.assertEqual(len(rows), 12)
        self.assertEqual(len(queries), 6)  # 3 match pages + 3 normalized stats batches
        sql = " ".join(q["sql"] for q in queries).lower()
        self.assertNotIn("raw_data", sql)
        self.assertNotIn("rawmatchdata", sql)
        self.assertNotIn("sofascore", sql)
        self.assertNotIn("offset", sql)
        self.assertTrue(all(q["sql"].lstrip().upper().startswith("SELECT") for q in queries))

    def test_csv_manifest_command_and_non_overwrite(self):
        self.match()
        with TemporaryDirectory() as temp, override_settings(BASE_DIR=Path(temp)):
            stream = io.StringIO()
            call_command("build_global_dataset", "--from", "2024-01-01", "--to", "2024-01-31",
                         "--limit", "2", "--output", "datasets/smoke.csv", stdout=stream)
            path = Path(temp) / "datasets/smoke.csv"
            with path.open(newline="") as file:
                reader = csv.DictReader(file)
                self.assertEqual(tuple(reader.fieldnames), COLUMNS)
                rows = list(reader)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["home_overall_last_5_xg_avg"], "")
            report = json.loads(path.with_suffix(".report.json").read_text())
            self.assertEqual(report["schema_version"], SCHEMA_VERSION)
            self.assertEqual(report["row_count"], 1)
            self.assertTrue(report["complete"])
            self.assertEqual(report["feature_count"], len(FEATURE_COLUMNS))
            self.assertEqual(report["feature_columns"], list(FEATURE_COLUMNS))
            for label in ("MAGICSCORE GLOBAL DATASET", "Schema:", "Provider:", "Period:", "Targets scanned:",
                          "Rows emitted:", "Cold-start rows:", "Rows with stats history:",
                          "Rows with xG history:", "Columns:", "Elapsed:", "Output:"):
                self.assertIn(label, stream.getvalue())
            original = path.read_bytes()
            with self.assertRaisesMessage(ValueError, "already exists"):
                GlobalDatasetBuilder(limit=1).export_csv(path)
            self.assertEqual(path.read_bytes(), original)

    def test_empty_csv_still_has_schema_and_report(self):
        with TemporaryDirectory() as temp, override_settings(BASE_DIR=Path(temp)):
            report = GlobalDatasetBuilder(limit=1).export_csv("datasets/empty.csv")
            self.assertEqual(report["row_count"], 0)
            self.assertEqual(len(Path(report["output"]).read_text().splitlines()), 1)

    def test_cli_safety_and_path_validation_without_queries(self):
        with self.assertNumQueries(0):
            for args in ([], ["--from", "2024-01-01"], ["--limit", "0"],
                         ["--from", "2024-02-01", "--to", "2024-01-01"]):
                with self.assertRaises(CommandError):
                    call_command("build_global_dataset", *args, "--output", "datasets/unused.csv", stdout=io.StringIO())
            with TemporaryDirectory() as temp, override_settings(BASE_DIR=Path(temp)):
                for path in ("../escape.csv", "datasets/../../escape.csv", "datasets/file.parquet"):
                    with self.assertRaises(ValueError):
                        GlobalDatasetBuilder(limit=1).export_csv(path)
                (Path(temp) / "datasets").mkdir()
                (Path(temp) / "datasets/link").symlink_to(Path(temp))
                with self.assertRaises(ValueError):
                    GlobalDatasetBuilder(limit=1).export_csv("datasets/link/escape.csv")

    def test_progress_includes_warmup_and_all_warning(self):
        self.match(-1)
        self.match()
        progress = []
        builder = GlobalDatasetBuilder(date_from=date(2024, 1, 1), date_to=date(2024, 1, 1),
                                       progress_every=1, progress=progress.append)
        list(builder.iter_rows())
        self.assertEqual(progress[0]["row_count"], 0)
        self.assertEqual(progress[-1]["row_count"], 1)
        with TemporaryDirectory() as temp, override_settings(BASE_DIR=Path(temp)):
            output = io.StringIO()
            call_command("build_global_dataset", "--all", "--output", "datasets/all.csv", stdout=output)
            self.assertIn("WARNING: --all", output.getvalue())

    def test_legacy_team_and_match_features_on_isolated_history(self):
        self.match(home_score=2, away_score=0)
        self.match(1, home_score=1, away_score=1)
        target = self.match(2, home_score=0, away_score=4)
        team = TeamFeatureBuilder(self.home, target.start_timestamp).build()
        match = MatchFeatureBuilder(target).build()
        for window in ("last_5", "last_10", "last_20"):
            overall = team["overall"][window]
            self.assertEqual(overall["matches"], 2)
            self.assertEqual(overall["form"]["points_per_match"], 2)
            self.assertEqual(overall["goals"]["goals_for_avg"], 1.5)
            self.assertEqual(match["home"]["overall"][window]["form"], overall["form"])

    def test_mixed_form_rates_and_coverage_reporting(self):
        first = self.match(home_score=2, away_score=0)
        self.stats(first, home_xg=0, home_shots=0)
        self.match(1, home_score=1, away_score=1)
        self.match(2, home_score=0, away_score=3)
        self.match(3)
        builder = GlobalDatasetBuilder(all_matches=True)
        row = list(builder.iter_rows())[-1]
        prefix = "home_overall_last_5_"
        self.assertAlmostEqual(row[prefix + "points_per_match"], 4/3)
        for metric in ("win_rate", "draw_rate", "loss_rate", "clean_sheet_rate", "failed_to_score_rate"):
            self.assertAlmostEqual(row[prefix + metric], 1/3)
        self.assertAlmostEqual(row[prefix + "goal_difference_avg"], -1/3)
        self.assertEqual(builder.report["rows_with_stats_history"], 3)
        self.assertEqual(builder.report["rows_with_xg_history"], 3)

    def test_legacy_builder_still_available(self):
        # Legacy code path is unchanged and still accepts SofaScore-era arguments.
        result = DatasetBuilder(tournament_id=999, season_id=999).build()
        self.assertEqual(result["created"], 0)


class PrimitiveTests(SimpleTestCase):
    def test_timestamp_and_duplicate_guards(self):
        state = PointInTimeState()
        kickoff = datetime(2024, 1, 1, tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            state.begin(kickoff.replace(tzinfo=None), 1)
        state.begin(kickoff, 1)
        for timestamp, match_id in ((kickoff, 1), (kickoff-timedelta(days=1), 2)):
            with self.assertRaises(ValueError):
                state.begin(timestamp, match_id)

    def test_large_same_timestamp_pending_is_bounded(self):
        state = PointInTimeState()
        kickoff = datetime(2024, 1, 1, tzinfo=timezone.utc)
        for index in range(100):
            state.begin(kickoff, index)
            self.assertEqual(state.features(1, 2, kickoff)["home_prior_matches"], 0)
            state.stage_result(1, 2, 1, 0, {})
        self.assertEqual(len(state.pending[1].overall), 20)
        state.begin(kickoff + timedelta(days=1), 101)
        self.assertEqual(state.features(1, 2, state.kickoff)["home_prior_matches"], 100)
        self.assertEqual(len(state.teams[1].overall), 20)

    def test_targets(self):
        row = targets(2, 1)
        self.assertEqual(tuple(row), TARGET_COLUMNS)
        self.assertEqual(list(row.values()), [2, 1, 3, 1, "H", 1, 0, 0, 1, 1, 1, 0, 1, 1, 1, 0])
        self.assertEqual(targets(0, 0)["target_result"], "D")
        self.assertEqual(targets(0, 2)["target_result"], "A")
        for home in range(5):
            for away in range(5):
                row = targets(home, away)
                self.assertEqual(row["target_home_win"] + row["target_draw"] + row["target_away_win"], 1)
                self.assertEqual(row["target_btts"], int(home > 0 and away > 0))
                for threshold in (1, 2, 3):
                    self.assertEqual(row[f"target_over_{threshold}_5"], int(home + away >= threshold + 1))

    def test_schema_contract(self):
        self.assertEqual(SCHEMA_VERSION, "global_api_football_v1")
        self.assertEqual(len(COLUMNS), len(set(COLUMNS)))
        self.assertFalse(set(FEATURE_COLUMNS) & set((*METADATA_COLUMNS, *TARGET_COLUMNS)))
        self.assertEqual(len(FEATURE_COLUMNS), 538)
        self.assertEqual(len(COLUMNS), 565)
        # Golden digest freezes names AND order independently of the writer.
        self.assertEqual(hashlib.sha256("\n".join(COLUMNS).encode()).hexdigest(),
                         "1b7c2899c2e16ac1b807ead0271c4b716a4614ffc0a2fcd8b54496d00ad2f6d5")

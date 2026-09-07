"""ML-001 deterministic SQLite fixtures; no provider clients or production settings."""
import io
import json
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from football.models import (
    ExternalMatchId, ExternalSeasonId, ExternalTournamentId, Match,
    MatchStatistics, RawMatchData, Season, Team, Tournament,
)
from predictions.services.readiness import AuditFailure, TrainingReadinessAudit, compatibility_report, safe_failure


class TrainingReadinessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        assert settings.SETTINGS_MODULE == "config.settings_test"
        assert connection.vendor == "sqlite"
        cls.home = Team.objects.create(name="Home")
        cls.away = Team.objects.create(name="Away")
        cls.tournament = Tournament.objects.create(name="Canonical league")
        cls.season = Season.objects.create(name="2024", tournament=cls.tournament)
        ExternalTournamentId.objects.create(tournament=cls.tournament, provider="api_football", external_id="99")
        ExternalSeasonId.objects.create(season=cls.season, provider="api_football", external_id="99:2024")
        cls.matches = []
        for i in range(5):
            match = Match.objects.create(home_team=cls.home, away_team=cls.away,
                tournament=cls.tournament, season=cls.season, status="finished", home_score=1, away_score=0,
                start_timestamp=datetime(2023 if i == 0 else 2024, 1, i+1, tzinfo=timezone.utc))
            cls.matches.append(match)
            ExternalMatchId.objects.create(match=match, provider="api_football", external_id=str(i))
        ExternalMatchId.objects.create(match=cls.matches[0], provider="api_football", external_id="alias")
        for i, status in enumerate(("empty", "success", "success", "error")):
            raw = RawMatchData.objects.create(match=cls.matches[i], provider="api_football", data_type="statistics",
                normalization_status=status, normalization_attempts=i,
                normalization_error="RuntimeError: secret-token-DO-NOT-PRINT" if status == "error" else "",
                data={"secret_payload": "DO-NOT-PRINT"})
            if status == "success":
                MatchStatistics.objects.create(match=cls.matches[i], provider="api_football", raw_source=raw,
                    home_xg=0.0, away_xg=1.2 if i == 1 else None, home_shots=0, away_shots=5)
        raw = RawMatchData.objects.create(match=cls.matches[1], provider="sofascore", data_type="statistics", data={})
        MatchStatistics.objects.create(match=cls.matches[1], provider="sofascore", raw_source=raw, home_xg=9, away_xg=9)
        cls.unrelated = Match.objects.create(sofascore_id=999, home_team=cls.home, away_team=cls.away,
            tournament=cls.tournament, season=cls.season, status="finished", home_score=2, away_score=1,
            start_timestamp=datetime(2022, 1, 1, tzinfo=timezone.utc))

    def test_universe_tiers_and_duplicate_mappings(self):
        report = TrainingReadinessAudit(field_coverage=True, details=True).run()
        self.assertEqual(report["summary"]["linked"], 5)
        self.assertEqual(report["summary"]["finished_scored"], 5)
        self.assertEqual(report["details"]["mappings"]["canonical_matches_with_multiple_api_ids"], 1)
        self.assertEqual(report["details"]["finished_scored_details"]["teams"], 2)
        self.assertEqual([report["tiers"][k]["count"] for k in ("CORE", "STATS", "XG")], [5, 2, 1])
        self.assertEqual(report["tiers"]["STATS"]["percentage"], 40)

    def test_raw_and_field_coverage(self):
        report = TrainingReadinessAudit(field_coverage=True, details=True).run()
        self.assertEqual(report["raw"]["coverage"]["statistics"], {"present": 4, "missing": 1, "percentage": 80})
        self.assertEqual(report["raw"]["normalization"], {"pending": 0, "success": 2, "empty": 1, "error": 1})
        self.assertEqual(report["raw"]["attempts"], {"0": 1, "1": 1, "2": 1, "ge3": 1})
        self.assertEqual(report["raw"]["error_signatures"], [{"signature": "RuntimeError", "count": 1}])
        fields = report["normalized"]["fields"]
        self.assertEqual([fields["xg"][k]["count"] for k in ("home", "away", "both", "partial", "missing")], [2, 1, 1, 1, 3])
        self.assertEqual(fields["shots"]["both"]["count"], 2)
        self.assertEqual(fields["possession"]["missing"]["count"], 5)
        self.assertEqual(report["normalized"]["linked_rows"], 2)

    def test_year_and_competition_identities(self):
        report = TrainingReadinessAudit(by_competition=True).run()
        self.assertEqual([(r["year"], r["finished_scored"]) for r in report["yearly"]], [(2023, 1), (2024, 4)])
        self.assertEqual(report["yearly"][0]["statistics_empty"], 1)
        self.assertEqual(report["yearly"][1]["xg_percentage"], 25)
        row = report["competitions"]["competition_seasons"][0]
        self.assertEqual(row["api_football_tournament_id"], "99")
        self.assertEqual(row["api_football_season_id"], "99:2024")
        self.assertEqual(row["tournament_id"], self.tournament.pk)
        self.assertEqual(row["finished_scored"], 5)
        self.assertEqual(row["normalized_stats"], 2)
        self.assertFalse(report["competitions"]["seasons_truncated"])

    def test_cli_json_and_human(self):
        stream = io.StringIO()
        call_command("audit_training_readiness", "--json", stdout=stream)
        report = json.loads(stream.getvalue())
        self.assertEqual(report["compatibility"]["dataset_builder"], "NOT_READY")
        self.assertNotIn("DO-NOT-PRINT", stream.getvalue())
        stream = io.StringIO()
        call_command("audit_training_readiness", stdout=stream)
        for text in ("MAGICSCORE TRAINING DATA READINESS", "CORE:", "TIME COVERAGE", "BLOCKERS", "RECOMMENDED NEXT STEP"):
            self.assertIn(text, stream.getvalue())
        self.assertNotIn("DO-NOT-PRINT", stream.getvalue())

    def test_strict_history_and_bounded_queries(self):
        # Target at earliest kickoff; an equal-time result must not count.
        target = self.matches[0]
        Match.objects.exclude(pk=target.pk).delete()  # isolated fixtures only
        for i in range(20):
            Match.objects.create(home_team=self.home, away_team=self.away, tournament=self.tournament,
                season=self.season, status="finished", home_score=1, away_score=0,
                start_timestamp=target.start_timestamp - timedelta(days=i))
        audit = TrainingReadinessAudit(history_sample=1)
        with CaptureQueriesContext(connection) as queries:
            history = audit.history()
        self.assertEqual(len(queries), 2)
        self.assertEqual(history["sampled"], 1)
        self.assertEqual([history["both_teams_prior"][str(k)]["count"] for k in (1, 5, 10, 20)], [1, 1, 1, 0])
        self.assertEqual(history["mode"], "estimate")

    def test_stats_requires_success_and_matching_source(self):
        RawMatchData.objects.filter(match=self.matches[1], provider="api_football").update(normalization_status="empty")
        report = TrainingReadinessAudit(field_coverage=True, details=True).run()
        self.assertEqual(report["tiers"]["CORE"]["count"], 5)
        self.assertEqual(report["tiers"]["STATS"]["count"], 1)
        self.assertEqual(report["tiers"]["XG"]["count"], 0)
        self.assertEqual(report["normalized"]["finished_scored_rows"]["count"], 2)

    def test_anomalies_and_statuses(self):
        Match.objects.filter(pk=self.matches[0].pk).update(home_score=-1)
        Match.objects.filter(pk=self.matches[1].pk).update(home_score=21)
        Match.objects.filter(pk=self.matches[2].pk).update(home_team=self.away)
        Match.objects.filter(pk=self.matches[3].pk).update(status="suspended")
        Match.objects.filter(pk=self.matches[4].pk).update(status="scheduled")
        report = TrainingReadinessAudit(field_coverage=True, details=True).run()
        self.assertEqual(report["summary"]["statuses"]["other"], 1)
        self.assertEqual(report["summary"]["statuses"]["scheduled"], 1)
        self.assertEqual(report["summary"]["anomalies"]["negative_scores"], 1)
        self.assertEqual(report["summary"]["anomalies"]["large_scores_warning"], 1)
        self.assertEqual(report["tiers"]["CORE"]["count"], 1)  # large score warning does not exclude

    def test_empty_archive_and_options(self):
        ExternalMatchId.objects.all().delete()
        report = TrainingReadinessAudit(history_sample=2).run()
        self.assertIsNone(report["tiers"]["CORE"]["percentage"])
        self.assertEqual(report["history"]["sampled"], 0)
        self.assertEqual(report["yearly"], [])
        for args in (("--history-sample", "-1"), ("--history-sample", "201"), ("--top", "0")):
            with self.assertRaises(CommandError):
                call_command("audit_training_readiness", *args)

    def test_static_findings_and_select_only(self):
        self.assertEqual(compatibility_report(), compatibility_report())
        self.assertEqual({f["status"] for f in compatibility_report()["findings"]}, {"PASS", "WARNING", "BLOCKER"})
        with CaptureQueriesContext(connection) as queries:
            TrainingReadinessAudit().run()
        for query in queries:
            sql = query["sql"].upper()
            self.assertTrue(sql.startswith(("SELECT", "SAVEPOINT", "RELEASE")), sql)
            self.assertNotIn('"DATA"', sql)
            self.assertNotIn('"RAW_DATA"', sql)

    def test_database_failure_is_sanitized(self):
        from django.db import DatabaseError
        with patch.object(TrainingReadinessAudit, "run", side_effect=DatabaseError("secret")):
            with self.assertRaises(CommandError) as caught:
                call_command("audit_training_readiness")
        self.assertNotIn("secret", str(caught.exception))

    def test_postgresql_safety_statements_without_postgresql(self):
        # Exercise the PostgreSQL guard branch entirely with mocks, no connection.
        with ExitStack() as stack:
            stack.enter_context(patch.object(connection, "vendor", "postgresql"))
            stack.enter_context(patch.object(connection, "in_atomic_block", False))
            stack.enter_context(patch.object(connection, "get_autocommit", return_value=True))
            cursor = stack.enter_context(patch.object(connection, "cursor"))
            stack.enter_context(patch("predictions.services.readiness.transaction.atomic", side_effect=nullcontext))
            for method in ("summary", "raw_coverage", "normalized_coverage", "tiers", "yearly", "competitions", "history"):
                stack.enter_context(patch.object(TrainingReadinessAudit, method, return_value={}))
            TrainingReadinessAudit().run()
        statements = [call.args[0] for call in cursor.return_value.__enter__.return_value.execute.call_args_list]
        self.assertEqual(statements, [
            "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
            "SET LOCAL statement_timeout = '15s'",
            "SET LOCAL lock_timeout = '1s'",
        ] * 5)

    def test_total_budget_stops_before_query(self):
        with patch("predictions.services.readiness.monotonic", side_effect=[0, 0] + [121] * 20):
            with self.assertRaises(AuditFailure) as caught:
                TrainingReadinessAudit().run()
        self.assertEqual(caught.exception.report["sections"]["summary"]["classification"], "total_budget")

    def test_equal_and_future_history_do_not_count(self):
        target = self.matches[-1]
        Match.objects.exclude(pk=target.pk).update(start_timestamp=target.start_timestamp)
        Match.objects.filter(pk=self.unrelated.pk).update(start_timestamp=target.start_timestamp + timedelta(days=1))
        result = TrainingReadinessAudit(history_sample=5).history()
        self.assertEqual(result["both_teams_prior"]["1"]["count"], 0)

    def test_wrong_source_and_wrong_season_are_not_eligible(self):
        source = RawMatchData.objects.get(match=self.matches[1], provider="sofascore")
        MatchStatistics.objects.filter(provider="sofascore").delete()
        MatchStatistics.objects.filter(match=self.matches[1], provider="api_football").update(raw_source=source)
        other = Tournament.objects.create(name="Other league")
        season = Season.objects.create(name="2024", tournament=other)
        Match.objects.filter(pk=self.matches[2].pk).update(season=season)
        result = TrainingReadinessAudit().run()
        self.assertEqual(result["tiers"]["CORE"]["count"], 4)
        self.assertEqual(result["tiers"]["STATS"]["count"], 0)
        self.assertEqual(result["summary"]["anomalies"]["season_tournament_mismatch"], 1)

    @staticmethod
    def timeout_error(code="57014"):
        from django.db import OperationalError
        cause = Exception("secret DSN and SQL")
        cause.sqlstate = code
        error = OperationalError("secret password provider JSON")
        error.__cause__ = cause
        return error

    def test_safe_classification(self):
        for code, expected in (("57014", "timeout"), ("55P03", "lock_timeout"),
                               ("08006", "database_error"), ("secret", "database_error")):
            result = safe_failure(self.timeout_error(code))
            self.assertEqual(result["classification"], expected)
            self.assertEqual(result["sqlstate"], None if code == "secret" else code)
            self.assertEqual(result["exception_class"], "OperationalError")
            self.assertNotIn("secret", json.dumps(result))

    def test_optional_timeout_keeps_core_and_continues(self):
        for code in ("57014", "55P03"):
            with self.subTest(code=code), patch.object(
                TrainingReadinessAudit, "normalized_coverage", side_effect=self.timeout_error(code)
            ):
                stream = io.StringIO()
                call_command("audit_training_readiness", "--json", "--field-coverage", "--history-sample", "1", stdout=stream)
                report = json.loads(stream.getvalue())
                self.assertEqual(report["status"], "partial")
                self.assertEqual(report["sections"]["normalized"]["status"], "skipped_timeout")
                self.assertEqual(report["sections"]["history"]["status"], "ok")
                self.assertEqual(report["tiers"]["CORE"]["count"], 5)
                self.assertNotIn("normalized", report)
                self.assertNotIn("secret", stream.getvalue())

    def test_essential_timeout_nonzero_with_valid_partial_json(self):
        stream = io.StringIO()
        with patch.object(TrainingReadinessAudit, "tiers", side_effect=self.timeout_error()):
            with self.assertRaises(CommandError) as caught:
                call_command("audit_training_readiness", "--json", stdout=stream)
        report = json.loads(stream.getvalue())
        self.assertEqual(report["summary"]["linked"], 5)
        self.assertEqual(report["sections"]["tiers"]["status"], "failed")
        self.assertEqual(report["status"], "failed")
        self.assertNotIn("secret", stream.getvalue() + str(caught.exception))

    def test_non_timeout_optional_error_is_fatal(self):
        with patch.object(TrainingReadinessAudit, "competitions", side_effect=self.timeout_error("08006")):
            with self.assertRaises(AuditFailure) as caught:
                TrainingReadinessAudit().run()
        self.assertEqual(caught.exception.report["sections"]["competitions"]["status"], "failed")

    def test_progress_precedes_execution_and_has_safe_failure(self):
        stream = io.StringIO()

        def fail():
            self.assertIn("tiers...", stream.getvalue())
            self.assertIn("OK —", stream.getvalue())
            raise self.timeout_error()

        with patch.object(TrainingReadinessAudit, "tiers", side_effect=fail):
            with self.assertRaises(CommandError):
                call_command("audit_training_readiness", stdout=stream)
        for expected in ("[1/6] summary...", "FAILED — timeout", "Section: tiers", "SQLSTATE: 57014", "Elapsed:"):
            self.assertIn(expected, stream.getvalue())
        self.assertNotIn("secret", stream.getvalue())

    def test_timings_and_exact_failed_query(self):
        count = 0

        from django.db.backends.sqlite3.base import SQLiteCursorWrapper
        original_execute = SQLiteCursorWrapper.execute

        def fail_second_select(cursor, sql, params=None):
            nonlocal count
            if sql.startswith("SELECT"):
                count += 1
                if count == 2:
                    raise self.timeout_error()
            return original_execute(cursor, sql, params)

        with patch.object(SQLiteCursorWrapper, "execute", fail_second_select):
            with self.assertRaises(AuditFailure) as caught:
                TrainingReadinessAudit().run()
        metadata = caught.exception.report["sections"]["summary"]
        self.assertEqual(metadata["query_name"], "universe_and_anomalies")
        self.assertEqual(metadata["query_number"], 2)
        self.assertEqual(metadata["queries"][0]["status"], "ok")
        self.assertEqual(metadata["queries"][1]["status"], "failed")
        self.assertGreaterEqual(metadata["elapsed_seconds"], 0)
        self.assertGreaterEqual(metadata["queries"][1]["elapsed_seconds"], 0)

    def test_default_disables_expensive_sections_and_matrix(self):
        with ExitStack() as stack:
            optional = [stack.enter_context(patch.object(TrainingReadinessAudit, name))
                        for name in ("history", "normalized_coverage", "archive_details")]
            with CaptureQueriesContext(connection) as queries:
                report = TrainingReadinessAudit().run()
            for method in optional:
                method.assert_not_called()
        self.assertEqual(report["sections"]["history"]["status"], "disabled")
        self.assertEqual(report["competitions"]["competition_seasons"], [])
        self.assertEqual(report["competitions"]["season_limit"], 0)
        self.assertFalse(any('season__name' in query["sql"] for query in queries))
        self.assertEqual(len([q for q in queries if q["sql"].startswith("SELECT")]), 9)

    def test_field_pairs_share_one_aggregate_without_distinct(self):
        audit = TrainingReadinessAudit()
        audit.summary_result = {"finished_scored": 5}
        with CaptureQueriesContext(connection) as queries:
            result = audit.normalized_coverage()
        self.assertEqual(len(queries), 3)
        field_query = queries[0]["sql"]
        self.assertIn("count_both_xg", field_query)
        self.assertIn("count_both_passes_pct", field_query)
        self.assertNotIn("DISTINCT", field_query)
        self.assertNotIn("ORDER BY", field_query)
        self.assertEqual(result["fields"]["xg"]["both"]["count"], 1)

    def test_competition_matrix_cap_and_top_limit(self):
        # Same tournament, many canonical seasons: one more than the cap.
        for i in range(101):
            season = Season.objects.create(name=f"Season {i}", tournament=self.tournament)
            match = Match.objects.create(home_team=self.home, away_team=self.away,
                tournament=self.tournament, season=season, status="finished", home_score=1, away_score=0,
                start_timestamp=self.matches[0].start_timestamp)
            ExternalMatchId.objects.create(match=match, provider="api_football", external_id=f"cap-{i}")
        with CaptureQueriesContext(connection) as queries:
            result = TrainingReadinessAudit(by_competition=True, top=1).competitions()
        self.assertEqual(len(result["top_tournaments"]), 1)
        self.assertEqual(len(result["competition_seasons"]), 100)
        self.assertTrue(result["seasons_truncated"])
        self.assertIn("LIMIT 1", queries[0]["sql"])
        self.assertIn("LIMIT 101", queries[1]["sql"])

    def test_postgresql_nested_transaction_is_rejected(self):
        with patch.object(connection, "vendor", "postgresql"):
            with self.assertRaisesRegex(ValueError, "autocommit"):
                TrainingReadinessAudit().run()

    def test_optional_failure_rolls_back_before_next_section(self):
        events = []

        class FakeTransaction:
            def __enter__(self):
                events.append("begin")

            def __exit__(self, exc_type, exc, tb):
                events.append("rollback" if exc_type else "commit")

        def fail():
            events.append("optional")
            raise self.timeout_error()

        def next_section():
            self.assertEqual(events[-3:], ["optional", "rollback", "begin"])
            return {}

        with ExitStack() as stack:
            stack.enter_context(patch.object(connection, "vendor", "postgresql"))
            stack.enter_context(patch.object(connection, "in_atomic_block", False))
            stack.enter_context(patch.object(connection, "get_autocommit", return_value=True))
            stack.enter_context(patch.object(connection, "cursor"))
            stack.enter_context(patch("predictions.services.readiness.transaction.atomic", FakeTransaction))
            for name in ("summary", "tiers", "raw_coverage", "yearly", "competitions"):
                stack.enter_context(patch.object(TrainingReadinessAudit, name, return_value={}))
            stack.enter_context(patch.object(TrainingReadinessAudit, "normalized_coverage", side_effect=fail))
            stack.enter_context(patch.object(TrainingReadinessAudit, "history", side_effect=next_section))
            report = TrainingReadinessAudit(field_coverage=True, history_sample=1).run()
        self.assertEqual(report["status"], "partial")
        self.assertEqual(events[-1], "commit")

    def test_postgresql_manual_transaction_is_rejected(self):
        with patch.object(connection, "vendor", "postgresql"), \
             patch.object(connection, "in_atomic_block", False), \
             patch.object(connection, "get_autocommit", return_value=False):
            with self.assertRaisesRegex(ValueError, "autocommit"):
                TrainingReadinessAudit().run()

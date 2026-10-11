import json

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from football.models import ExternalMatchId
from predictions.management.commands.validate_oddspapi_fallback import (
    Command,
    OddsPapiClient,
    batch_filename,
    chunked,
    classify_market,
    collect_batches,
    match_oddspapi_v1_legacy,
    market_report,
    normalize_legacy_team_name,
)


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        return self.payload


class ValidateOddsPapiFallbackTests(SimpleTestCase):
    def test_legacy_matcher_profile_normalization_gates_and_assignment(self):
        kickoff = datetime.fromisoformat("2026-09-27T12:00:00+00:00")
        local_best = SimpleNamespace(
            pk=10,
            start_timestamp=kickoff,
            home_team=SimpleNamespace(name="Real Ladies II FC"),
            away_team=SimpleNamespace(name="City U-19 SC"),
        )
        local_second = SimpleNamespace(
            pk=20,
            start_timestamp=kickoff,
            home_team=SimpleNamespace(name="Other W AFC"),
            away_team=SimpleNamespace(name="Town U19 CF"),
        )
        common = {
            "startTime": "2026-09-27T12:00:00Z",
            "participant1Name": "Real Women Reserves",
            "participant2Name": "City U19",
        }
        fixtures = [
            {**common, "fixtureId": "fixture-a"},
            {**common, "fixtureId": "fixture-z"},
            {
                **common,
                "fixtureId": "men-structure-rejected",
                "participant1Name": "Real Reserves",
            },
        ]

        accepted, audit = match_oddspapi_v1_legacy(
            [local_best, local_second], fixtures
        )

        self.assertEqual(normalize_legacy_team_name("Real Ladies II FC"), "real w 2")
        self.assertEqual(normalize_legacy_team_name("Example FC B"), "example 2")
        self.assertEqual(audit["matcher_profile"], "oddspapi_match_v1_legacy")
        self.assertGreater(audit["structural_rejections"], 0)
        self.assertEqual(audit["proposal_count"], 2)
        self.assertEqual(audit["trusted_before_one_to_one_count"], 2)
        self.assertEqual(audit["duplicate_match_conflicts"], 1)
        self.assertEqual(audit["duplicate_fixture_conflicts"], 0)
        self.assertEqual(audit["final_accepted_count"], 1)
        # Equal score/margin proposals use the exact reverse tuple ordering.
        self.assertEqual(accepted[0][1]["fixtureId"], "fixture-z")

    def test_team_total_classification_uses_team_one_as_home(self):
        base = {"period": "fulltime"}
        self.assertEqual(
            classify_market({**base, "marketName": "Over Under Team 1", "marketType": "teamtotals-team1"}),
            "HOME_TEAM_TOTAL",
        )
        self.assertEqual(
            classify_market({**base, "marketName": "Over Under Team 2", "marketType": "teamtotals-team2"}),
            "AWAY_TEAM_TOTAL",
        )

    def test_tournament_batches_never_exceed_five(self):
        batches = chunked([str(value) for value in range(12)], 5)
        self.assertEqual([len(batch) for batch in batches], [5, 5, 2])
        with self.assertRaisesRegex(ValueError, "between 1 and 5"):
            chunked(["1"], 6)

    def test_429_retry_ms_is_respected_with_safety_margin(self):
        session = Mock()
        session.get.side_effect = [
            FakeResponse(429, {"retryMs": 1500}),
            FakeResponse(200, [{"fixtureId": "wanted"}]),
        ]
        sleep = Mock()
        client = OddsPapiClient("secret-never-logged", session=session, sleep=sleep)

        payload = client.odds_by_tournaments([1, 2], "1xbet")

        self.assertEqual(payload[0]["fixtureId"], "wanted")
        sleep.assert_called_once_with(1.75)
        self.assertEqual(session.get.call_count, 2)

    def test_skip_existing_resumes_without_requesting_successful_batch(self):
        selected = [{"rank": rank, "tournament_id": str(rank)} for rank in range(1, 6)]
        with TemporaryDirectory() as directory:
            output_dir = Path(directory)
            path = output_dir / batch_filename(1, 5, ["1", "2", "3", "4", "5"])
            path.write_text(json.dumps([{"fixtureId": "cached"}]), encoding="utf-8")
            factory = Mock(side_effect=AssertionError("network client must not be created"))

            fixtures = collect_batches(
                selected, output_dir, "1xbet", 5, True, False, factory
            )

        self.assertEqual([row["fixtureId"] for row in fixtures], ["cached"])
        factory.assert_not_called()

    def test_report_filters_extra_tournament_and_date_fixtures(self):
        definitions = {
            "101": {
                "period": "fulltime", "marketType": "1x2", "marketName": "Full Time Result"
            }
        }
        target = {
            "fixture_id": "target", "tournament_id": "10",
            "start_time": "2026-09-27T12:00:00Z", "category": "England",
        }
        fixture = {
            "fixtureId": "target", "tournamentId": 10, "startTime": "2026-09-27T12:00:00Z",
            "bookmakerOdds": {"1xbet": {"markets": {"101": {}}}},
        }
        wrong_tournament = {**fixture, "tournamentId": 11}
        wrong_date = {**fixture, "startTime": "2026-09-28T12:00:00Z"}

        report = market_report(
            [wrong_tournament, wrong_date, fixture], [target], "1xbet", definitions
        )

        self.assertEqual(report["targets"], 1)
        self.assertEqual(report["fixture_return"]["count"], 1)
        self.assertEqual(report["markets"]["1x2"]["count"], 1)

    def test_trusted_matching_never_writes_external_match_id(self):
        local = SimpleNamespace(
            pk=1,
            start_timestamp=datetime.fromisoformat("2026-09-27T12:00:00+00:00"),
            home_team=SimpleNamespace(name="Alpha FC"),
            away_team=SimpleNamespace(name="Beta Club"),
        )
        fixture = {
            "fixtureId": "odds-1", "startTime": "2026-09-27T12:00:00Z",
            "participant1Name": "Alpha", "participant2Name": "Beta",
        }
        with patch.object(ExternalMatchId.objects, "create") as create:
            matched = Command().trusted_matches([local], [fixture])

        self.assertEqual(len(matched), 1)
        create.assert_not_called()

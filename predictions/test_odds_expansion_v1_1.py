from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from predictions.services.odds_foundation.domain import (
    CanonicalQuote,
    Cutoff,
    IdentityClass,
    IdentityResolution,
    MarketId,
    SelectionId,
)
from predictions.services.odds_foundation.expansion import (
    complementarity,
    cutoff_gap_rows,
    plan_capture,
    quota_configuration,
    readiness_board,
    target_window,
)
from predictions.services.odds_foundation.repository import InMemoryOddsRepository
from predictions.management.commands.capture_magicscore_odds_targets import (
    CaptureBudgetPaused,
    fetch_complete_receipt,
)


UTC = timezone.utc
KICKOFF = datetime(2026, 9, 30, 18, tzinfo=UTC)


def fixture(pk=1, kickoff=KICKOFF):
    return SimpleNamespace(id=pk, start_timestamp=kickoff)


def identity(pk=1, classification=IdentityClass.SAFE):
    return IdentityResolution(
        pk if classification is IdentityClass.SAFE else None,
        f"api-{pk}", classification, 1.0 if classification is IdentityClass.SAFE else 0.7,
        "test",
    )


def core_quotes(pk=1, captured_at=None, provider="api_football", identity_value=None):
    captured_at = captured_at or KICKOFF - timedelta(hours=24)
    identity_value = identity_value or identity(pk)
    specs = (
        (MarketId.MATCH_WINNER_1X2, None, ((SelectionId.HOME, 2.2), (SelectionId.DRAW, 3.2), (SelectionId.AWAY, 3.4))),
        (MarketId.TOTAL_GOALS_25, 2.5, ((SelectionId.OVER, 1.9), (SelectionId.UNDER, 1.9))),
        (MarketId.BTTS, None, ((SelectionId.YES, 1.8), (SelectionId.NO, 2.0))),
    )
    return tuple(
        CanonicalQuote(
            fixture_id=pk, market=market, selection=selection, line=line,
            decimal_odds=odds, provider=provider, bookmaker="book",
            captured_at=captured_at, kickoff_at=KICKOFF, identity=identity_value,
        )
        for market, line, selections in specs for selection, odds in selections
    )


class TargetWindowTests(SimpleTestCase):
    def test_target_time_calculations_follow_foundation_cutoffs(self):
        self.assertEqual(target_window(KICKOFF, Cutoff.T24).target_time, KICKOFF - timedelta(hours=24))
        self.assertEqual(target_window(KICKOFF, Cutoff.T3).target_time, KICKOFF - timedelta(hours=3))

    def test_close_is_strictly_pre_kickoff(self):
        window = target_window(KICKOFF, Cutoff.CLOSE)
        self.assertLess(window.closes_at, KICKOFF)
        self.assertEqual(window.closes_at, KICKOFF - timedelta(minutes=5))


class CapturePlanningTests(SimpleTestCase):
    def test_already_satisfied_target_is_not_actionable(self):
        repo = InMemoryOddsRepository(core_quotes())
        plan = plan_capture(
            [fixture()], repo, now=KICKOFF - timedelta(hours=24), provider_ids={1: "api-1"},
            max_requests=10,
        )
        self.assertNotIn("T24", [row["cutoff"] for row in plan["targets"]])

    def test_stale_target_remains_actionable_in_window(self):
        repo = InMemoryOddsRepository(core_quotes(captured_at=KICKOFF - timedelta(hours=31)))
        plan = plan_capture(
            [fixture()], repo, now=KICKOFF - timedelta(hours=24), provider_ids={1: "api-1"},
            max_requests=10,
        )
        row = next(row for row in plan["targets"] if row["cutoff"] == "T24")
        self.assertTrue(row["affordable"])
        self.assertIn("STALE_QUOTE", row["blockers"])

    @patch.dict("os.environ", {
        "API_FOOTBALL_DAILY_LIMIT": "100",
        "API_FOOTBALL_DAILY_RESERVE": "20",
        "API_FOOTBALL_QUOTA_BUDGETS": '{"recent":5,"odds":20,"odds_retry":30,"odds_m20":10}',
    }, clear=False)
    def test_quota_budget_uses_configured_values(self):
        quota = quota_configuration(max_requests=7)
        self.assertEqual(quota["available_for_this_plan"], 7)
        self.assertEqual(quota["categories"]["missing_market_retry"], 30)
        self.assertEqual(quota["emergency_recovery_reserve"], 20)

    def test_high_value_fixture_wins_target_priority(self):
        plan = plan_capture(
            [fixture(1), fixture(2)], InMemoryOddsRepository(),
            now=KICKOFF - timedelta(hours=24), provider_ids={1: "a", 2: "b"},
            high_value_fixture_ids=frozenset((2,)), max_requests=1,
        )
        affordable = [row for row in plan["targets"] if row["affordable"]]
        self.assertEqual(affordable[0]["fixture_id"], 2)

    def test_budget_prevents_duplicate_naive_cutoff_polling(self):
        plan = plan_capture(
            [fixture()], InMemoryOddsRepository(), now=KICKOFF - timedelta(hours=24),
            provider_ids={1: "api-1"}, max_requests=10,
        )
        due = [row for row in plan["targets"] if row["disposition"] == "ACTIONABLE"]
        self.assertEqual([row["cutoff"] for row in due], ["T24"])

    def test_known_pagination_is_included_in_request_cost(self):
        plan = plan_capture(
            [fixture()], InMemoryOddsRepository(), now=KICKOFF - timedelta(hours=24),
            provider_ids={1: "api-1"}, request_cost_by_fixture={1: 3}, max_requests=2,
        )
        t24 = next(row for row in plan["targets"] if row["cutoff"] == "T24")
        self.assertEqual(t24["expected_requests"], 3)
        self.assertFalse(t24["affordable"])
        self.assertEqual(t24["disposition"], "QUOTA_DEFERRED")


class GapAndCoverageTests(SimpleTestCase):
    def test_no_provider_event_reason(self):
        rows = cutoff_gap_rows([fixture()], InMemoryOddsRepository())
        t24 = next(row for row in rows if row["cutoff"] == "T24")
        self.assertIn("NO_PROVIDER_EVENT", t24["reason"])

    def test_ambiguous_identity_cannot_inflate_coverage(self):
        ambiguous = identity(classification=IdentityClass.AMBIGUOUS)
        repo = InMemoryOddsRepository(core_quotes(identity_value=ambiguous))
        rows = cutoff_gap_rows([fixture()], repo)
        t24 = next(row for row in rows if row["cutoff"] == "T24")
        self.assertIn("NO_SAFE_IDENTITY", t24["reason"])
        board = readiness_board([fixture()], repo)
        self.assertEqual(board["by_cutoff"]["T24"]["M10-v2"]["count"], 0)

    def test_provider_complementarity_and_marginal_value(self):
        quotes = (*core_quotes(provider="api_football"), *core_quotes(provider="oddspapi"))
        board = complementarity([fixture()], InMemoryOddsRepository(quotes))
        self.assertEqual(board["fixture_source_combinations"]["api_football+oddspapi"]["count"], 1)
        self.assertIn(
            "api_football",
            board["marginal_provider_contribution"]["T24"]["MATCH_WINNER_1X2"],
        )

    def test_model_readiness_is_recalculated_per_cutoff(self):
        board = readiness_board([fixture()], InMemoryOddsRepository(core_quotes()))
        self.assertEqual(board["by_cutoff"]["T24"]["M10-v2"]["count"], 1)
        self.assertEqual(board["by_cutoff"]["T12"]["M10-v2"]["count"], 0)
        self.assertEqual(board["ANY_USABLE_CUTOFF"]["M10-v2"]["count"], 1)


class CompleteReceiptTests(SimpleTestCase):
    def test_partial_pages_never_return_a_canonical_receipt(self):
        class Client:
            request_count = 0

            def get(self, endpoint, params, use_cache, before_request):
                before_request()
                self.request_count += 1
                return {
                    "paging": {"current": 1, "total": 2},
                    "response": [{"bookmakers": []}],
                }

        client = Client()

        def guard():
            if client.request_count == 1:
                raise CaptureBudgetPaused("synthetic quota boundary")

        with self.assertRaises(CaptureBudgetPaused):
            fetch_complete_receipt(client, "123", guard)
        self.assertEqual(client.request_count, 1)

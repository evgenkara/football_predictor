import json
import os

from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from football.models import (
    ExternalMatchId,
    ExternalProvider,
    Match,
    Season,
    Team,
    Tournament,
)
from predictions.management.commands.collect_oddspapi_fallback_shadow import (
    ShadowOddsPapiClient,
    filter_target_fixtures,
    persist_mapping_safely,
    resolve_fixture_mappings,
    usable_api_match_ids,
)
from predictions.management.commands.report_oddspapi_shadow_coverage import (
    _price_change_age_bucket,
    build_shadow_report,
)
from predictions.management.commands.report_oddspapi_shadow_missing_targets import (
    build_missing_targets_report,
)
from predictions.management.commands.validate_oddspapi_fallback import chunked
from predictions.models import (
    ApiFootballOddsSnapshot,
    CanonicalOddsQuote,
    OddsPapiOddsSnapshot,
)
from predictions.services.oddspapi_odds import (
    normalize_snapshot,
    parse_bookmaker_payload,
)


KICKOFF = datetime(2030, 1, 2, 12, tzinfo=dt_timezone.utc)
CAPTURED = KICKOFF - timedelta(hours=24)


def definition(
    market_id,
    name,
    market_type,
    outcomes,
    handicap=0,
    period="fulltime",
):
    return {
        "marketId": market_id,
        "sportId": 10,
        "marketName": name,
        "marketType": market_type,
        "period": period,
        "handicap": handicap,
        "outcomes": [
            {"outcomeId": outcome_id, "outcomeName": outcome_name}
            for outcome_id, outcome_name in outcomes
        ],
    }


DEFINITIONS = {
    "101": definition(101, "Full Time Result", "1x2", [(101, "1"), (102, "X"), (103, "2")]),
    "104": definition(104, "Both Teams To Score", "bothteamsscore", [(104, "Yes"), (105, "No")]),
    "106": definition(106, "Double Chance Full Time", "doublechance", [(106, "1X"), (107, "12"), (108, "2X")]),
    "109": definition(109, "Over Under Full Time", "totals", [(109, "Over"), (110, "Under")], 2.5),
    "111": definition(111, "Asian Handicap", "spreads", [(111, "1"), (112, "2")], -0.25),
    "113": definition(113, "Over Under Team 1", "teamtotals-team1", [(113, "Over"), (114, "Under")], 1.5),
    "115": definition(115, "Over Under Team 2", "teamtotals-team2", [(115, "Over"), (116, "Under")], 1.5),
    "201": definition(
        201,
        "Corners - Over Under Full Time",
        "totals-corners",
        [(2011, "Over"), (2012, "Under")],
        9.5,
    ),
    "203": definition(
        203,
        "Corners - Over Under Team 1",
        "teamtotals-corners-team1",
        [(2031, "Over"), (2032, "Under")],
        4.5,
    ),
    "205": definition(
        205,
        "Corners - Handicap",
        "spread-corners",
        [(2051, "1"), (2052, "2")],
        -1.5,
    ),
    "207": definition(
        207,
        "Corners - 1X2",
        "1x2-corners",
        [(2071, "1"), (2072, "X"), (2073, "2")],
    ),
    "209": definition(
        209,
        "Corners - Over Under First Half",
        "totals-corners",
        [(2091, "Over"), (2092, "Under")],
        4.5,
        period="p1",
    ),
    "301": definition(
        301,
        "Bookings - Over Under Full Time",
        "totals-bookings",
        [(3011, "Over"), (3012, "Under")],
        3.5,
    ),
    "303": definition(
        303,
        "Bookings - Over Under Team 1",
        "teamtotals-bookings-team1",
        [(3031, "Over"), (3032, "Under")],
        1.5,
    ),
    "999": definition(
        999,
        "Corners Mystery",
        "corners",
        [(999, "Over")],
        8.5,
    ),
}


def market(*outcomes, bookmaker_market_id=None):
    payload = {
        "outcomes": {
            str(outcome_id): {
                "players": {
                    "0": {
                        "price": price,
                        "changedAt": "2030-01-01T10:00:00Z",
                    }
                }
            }
            for outcome_id, price in outcomes
        }
    }

    if bookmaker_market_id is not None:
        payload["bookmakerMarketId"] = bookmaker_market_id

    return payload


def fixture_payload(
    markets=None, fixture_id="fx-1", tournament_id="8", has_odds=True
):
    return {
        "fixtureId": fixture_id,
        "tournamentId": tournament_id,
        "startTime": KICKOFF.isoformat(),
        "updatedAt": "2030-01-01T10:00:00Z",
        "participant1Name": "Alpha",
        "participant2Name": "Beta",
        "hasOdds": has_odds,
        "bookmakerOdds": {"1xbet": {"markets": markets or {}}},
    }


class ParserTests(SimpleTestCase):
    def parse(self, market_id, value):
        return parse_bookmaker_payload(
            fixture_payload({str(market_id): value}), "1xbet", DEFINITIONS
        )

    def test_full_time_result(self):
        result = self.parse(101, market((101, 2.1), (102, 3.2), (103, 3.4)))
        self.assertEqual({quote["selection"] for quote in result.quotes}, {"HOME", "DRAW", "AWAY"})
        self.assertEqual({quote["market_family"] for quote in result.quotes}, {"RESULT_1X2"})

    def test_btts_yes_no(self):
        result = self.parse(104, market((104, 1.9), (105, 1.95)))
        self.assertEqual({quote["selection"] for quote in result.quotes}, {"YES", "NO"})

    def test_double_chance(self):
        result = self.parse(106, market((106, 1.2), (107, 1.3), (108, 1.4)))
        self.assertEqual(
            {quote["selection"] for quote in result.quotes},
            {"HOME_DRAW", "HOME_AWAY", "DRAW_AWAY"},
        )

    def test_full_time_totals_preserve_line(self):
        result = self.parse(109, market((109, 1.91), (110, 1.99)))
        self.assertEqual({quote["line"] for quote in result.quotes}, {Decimal("2.500")})
        self.assertEqual({quote["market_family"] for quote in result.quotes}, {"TOTALS"})

    def test_asian_handicap_preserves_signed_line(self):
        result = self.parse(111, market((111, 1.91), (112, 1.99)))
        self.assertEqual({quote["line"] for quote in result.quotes}, {Decimal("-0.250")})
        self.assertEqual({quote["selection"] for quote in result.quotes}, {"HOME", "AWAY"})

    def test_team_one_is_home_total(self):
        result = self.parse(113, market((113, 1.8), (114, 2.0)))
        self.assertEqual({(q["market_family"], q["team_scope"]) for q in result.quotes}, {("TEAM_TOTAL", "HOME")})

    def test_team_two_is_away_total(self):
        result = self.parse(115, market((115, 1.8), (116, 2.0)))
        self.assertEqual({(q["market_family"], q["team_scope"]) for q in result.quotes}, {("TEAM_TOTAL", "AWAY")})

    def test_corners_total_full_time(self):
        result = self.parse(
            201,
            market(
                (2011, 1.91),
                (2012, 1.99),
                bookmaker_market_id="Corners|17",
            ),
        )
        self.assertEqual(
            {
                (
                    q["period"],
                    q["market_family"],
                    q["team_scope"],
                    q["line"],
                    q["selection"],
                )
                for q in result.quotes
            },
            {
                (
                    "FULL_TIME",
                    "CORNERS_TOTAL",
                    "NONE",
                    Decimal("9.500"),
                    "OVER",
                ),
                (
                    "FULL_TIME",
                    "CORNERS_TOTAL",
                    "NONE",
                    Decimal("9.500"),
                    "UNDER",
                ),
            },
        )

    def test_corners_team_total_home(self):
        result = self.parse(
            203,
            market(
                (2031, 1.9),
                (2032, 1.9),
                bookmaker_market_id="Corners|15",
            ),
        )
        self.assertEqual(
            {
                (
                    q["market_family"],
                    q["team_scope"],
                )
                for q in result.quotes
            },
            {
                (
                    "CORNERS_TEAM_TOTAL",
                    "HOME",
                )
            },
        )

    def test_corners_handicap(self):
        result = self.parse(
            205,
            market(
                (2051, 1.91),
                (2052, 1.99),
                bookmaker_market_id="Corners|2",
            ),
        )
        self.assertEqual(
            {
                q["selection"]
                for q in result.quotes
            },
            {
                "HOME",
                "AWAY",
            },
        )
        self.assertEqual(
            {
                q["line"]
                for q in result.quotes
            },
            {
                Decimal("-1.500"),
            },
        )

    def test_corners_first_half_period(self):
        result = self.parse(
            209,
            market(
                (2091, 1.91),
                (2092, 1.99),
                bookmaker_market_id="Corners 1st half|17",
            ),
        )
        self.assertEqual(
            {
                q["period"]
                for q in result.quotes
            },
            {
                "FIRST_HALF",
            },
        )

    def test_yellow_cards_total_requires_explicit_raw_semantics(self):
        supported = self.parse(
            301,
            market(
                (3011, 1.91),
                (3012, 1.99),
                bookmaker_market_id="Yellow Cards|17",
            ),
        )

        self.assertEqual(
            {
                q["market_family"]
                for q in supported.quotes
            },
            {
                "YELLOW_CARDS_TOTAL",
            },
        )

        generic = self.parse(
            301,
            market(
                (3011, 1.91),
                (3012, 1.99),
                bookmaker_market_id="Bookings|17",
            ),
        )

        self.assertEqual(
            generic.quotes,
            [],
        )
        self.assertEqual(
            generic.unsupported_market_count,
            1,
        )

    def test_unsupported_market_is_counted_and_not_guessed(self):
        result = self.parse(999, market((999, 1.8)))
        self.assertEqual(result.quotes, [])
        self.assertEqual(result.unsupported_market_count, 1)

    def test_one_malformed_market_does_not_break_fixture(self):
        payload = fixture_payload({
            "101": market((101, 2.1), (102, 3.2), (103, 3.4)),
            "104": market((104, 0), (105, 1.9)),
        })
        result = parse_bookmaker_payload(payload, "1xbet", DEFINITIONS)
        self.assertEqual(result.canonical_quote_count, 3)
        self.assertEqual(result.malformed_market_count, 1)


class DatabaseFixtureMixin:
    @classmethod
    def setUpTestData(cls):
        cls.home = Team.objects.create(name="Alpha")
        cls.away = Team.objects.create(name="Beta")
        cls.tournament = Tournament.objects.create(name="League")
        cls.season = Season.objects.create(name="2030", tournament=cls.tournament)
        cls.match = Match.objects.create(
            home_team=cls.home,
            away_team=cls.away,
            tournament=cls.tournament,
            season=cls.season,
            start_timestamp=KICKOFF,
        )

    def snapshot(self, **overrides):
        values = {
            "match": self.match,
            "fixture_id": "fx-1",
            "bookmaker": "1xbet",
            "snapshot_label": "T24",
            "kickoff": KICKOFF,
            "captured_at": CAPTURED,
            "hours_to_kickoff": 24,
            "available": True,
            "market_count": 1,
            "raw_data": fixture_payload({"109": market((109, "1.9123"), (110, "1.9876"))}),
        }
        values.update(overrides)
        return OddsPapiOddsSnapshot.objects.create(**values)


class ModelAndNormalizationTests(DatabaseFixtureMixin, TestCase):
    def test_snapshot_uniqueness_and_immutable_raw_data(self):
        snapshot = self.snapshot()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.snapshot(fixture_id="different")
        snapshot.raw_data = {"changed": True}
        with self.assertRaisesMessage(Exception, "immutable"):
            snapshot.save()

    def test_canonical_quote_uniqueness_with_null_line(self):
        snapshot = self.snapshot(raw_data=fixture_payload({"101": market((101, 2), (102, 3), (103, 4))}))
        normalize_snapshot(snapshot, DEFINITIONS)
        quote = snapshot.canonical_quotes.get(selection="HOME")
        quote.pk = None
        with self.assertRaises(IntegrityError), transaction.atomic():
            quote.save(force_insert=True)

    def test_v2_can_upgrade_legacy_success_snapshot_with_corners(self):
        snapshot = self.snapshot(
            raw_data=fixture_payload({
                "201": market(
                    (2011, 1.91),
                    (2012, 1.99),
                    bookmaker_market_id="Corners|17",
                ),
            }),
        )

        OddsPapiOddsSnapshot.objects.filter(
            pk=snapshot.pk,
        ).update(
            normalization_status=(
                OddsPapiOddsSnapshot.NormalizationStatus.SUCCESS
            ),
            normalization_version="",
        )

        snapshot.refresh_from_db()

        result = normalize_snapshot(
            snapshot,
            DEFINITIONS,
        )

        snapshot.refresh_from_db()

        self.assertEqual(
            result["quotes_created"],
            2,
        )

        self.assertEqual(
            snapshot.normalization_version,
            "oddspapi_v2",
        )

        self.assertEqual(
            snapshot.canonical_quotes.filter(
                market_family="CORNERS_TOTAL",
            ).count(),
            2,
        )

    def test_corner_total_satisfies_database_line_constraint(self):
        snapshot = self.snapshot(
            raw_data=fixture_payload({
                "201": market(
                    (2011, 1.91),
                    (2012, 1.99),
                    bookmaker_market_id="Corners|17",
                ),
            }),
        )

        normalize_snapshot(
            snapshot,
            DEFINITIONS,
        )

        quote = snapshot.canonical_quotes.get(
            selection="OVER",
        )

        self.assertEqual(
            quote.market_family,
            "CORNERS_TOTAL",
        )
        self.assertEqual(
            quote.line,
            Decimal("9.500"),
        )

    def test_pre_kickoff_constraint_applies_to_scheduled_but_not_close(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.snapshot(captured_at=KICKOFF, hours_to_kickoff=0)
        close = self.snapshot(
            snapshot_label="CLOSE",
            captured_at=KICKOFF + timedelta(seconds=1),
            hours_to_kickoff=-1 / 3600,
        )
        self.assertIsNotNone(close.pk)

    def test_decimal_precision_round_trip(self):
        snapshot = self.snapshot()
        normalize_snapshot(snapshot, DEFINITIONS)
        quote = snapshot.canonical_quotes.get(selection="OVER")
        quote.refresh_from_db()
        self.assertEqual(quote.line, Decimal("2.500"))
        self.assertEqual(quote.decimal_odds, Decimal("1.9123"))

    def test_repeated_normalization_is_idempotent(self):
        snapshot = self.snapshot()
        first = normalize_snapshot(snapshot, DEFINITIONS)
        snapshot.refresh_from_db()
        second = normalize_snapshot(snapshot, DEFINITIONS)
        self.assertEqual(first["quotes_created"], 2)
        self.assertEqual(second["quotes_created"], 0)
        self.assertEqual(second["quotes_existing"], 2)
        self.assertEqual(CanonicalOddsQuote.objects.count(), 2)


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class CollectorTests(DatabaseFixtureMixin, TestCase):
    def test_usable_api_is_not_fallback_and_missing_is(self):
        second = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=1),
        )
        ApiFootballOddsSnapshot.objects.create(
            match=self.match, fixture_id="api-1", snapshot_label="T24",
            kickoff=KICKOFF, captured_at=CAPTURED, hours_to_kickoff=24,
            available=True, bookmaker_count=1, bet_count=1,
        )
        usable = usable_api_match_ids([self.match, second], "T24")
        self.assertEqual(usable, {self.match.pk})
        self.assertIn(second.pk, {m.pk for m in [self.match, second] if m.pk not in usable})

    def test_known_external_id_is_direct_mapping(self):
        ExternalMatchId.objects.create(match=self.match, provider=ExternalProvider.ODDSPAPI, external_id="fx-1")
        resolved, _audit = resolve_fixture_mappings([self.match], [fixture_payload()])
        self.assertEqual(resolved[0][2], "known")

    @patch("predictions.management.commands.collect_oddspapi_fallback_shadow.match_oddspapi_v1_legacy")
    def test_unknown_fixture_uses_shared_legacy_matcher(self, matcher):
        matcher.return_value = ([(self.match, fixture_payload())], {"ok": True})
        resolved, _audit = resolve_fixture_mappings([self.match], [fixture_payload()])
        matcher.assert_called_once()
        self.assertEqual(resolved[0][2], "inferred")

    def test_default_does_not_persist_but_explicit_persistence_does(self):
        resolve_fixture_mappings([self.match], [fixture_payload()])
        self.assertFalse(ExternalMatchId.objects.exists())
        self.assertEqual(persist_mapping_safely(self.match, "fx-1"), "created")
        self.assertEqual(persist_mapping_safely(self.match, "fx-1"), "existing")

    def test_conflicting_mapping_is_not_overwritten(self):
        other = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=1),
        )
        ExternalMatchId.objects.create(match=other, provider=ExternalProvider.ODDSPAPI, external_id="fx-1")
        resolved, audit = resolve_fixture_mappings([self.match], [fixture_payload()])
        self.assertEqual(resolved, [])
        self.assertEqual(audit["mapping_conflicts"], 1)
        self.assertEqual(persist_mapping_safely(self.match, "fx-1"), "conflict")
        self.assertEqual(ExternalMatchId.objects.get(external_id="fx-1").match_id, other.pk)

    def test_batches_are_capped_at_five(self):
        self.assertEqual([len(batch) for batch in chunked(list(range(12)), 5)], [5, 5, 2])

    def test_fixture_board_429_retry_ms(self):
        session = Mock()
        session.get.side_effect = [FakeResponse(429, {"retryMs": 1000}), FakeResponse(200, [])]
        sleep = Mock()
        client = ShadowOddsPapiClient("secret", session=session, sleep=sleep)
        client.fixture_board(CAPTURED, KICKOFF, "1xbet")
        sleep.assert_called_once_with(1.25)

    def test_fixture_board_429_retry_after_seconds(self):
        session = Mock()
        session.get.side_effect = [FakeResponse(429, {"retryAfter": 2}), FakeResponse(200, [])]
        sleep = Mock()
        client = ShadowOddsPapiClient("secret", session=session, sleep=sleep)
        client.fixture_board(CAPTURED, KICKOFF, "1xbet")
        sleep.assert_called_once_with(2.25)

    def test_extra_tournament_fixture_is_filtered(self):
        targets = [{"fixture_id": "fx-1", "tournament_id": "8", "start_time": KICKOFF.isoformat()}]
        returned = [fixture_payload(), fixture_payload(fixture_id="extra")]
        self.assertEqual(set(filter_target_fixtures(returned, targets)), {"fx-1"})

    def test_full_cached_rerun_is_idempotent_and_does_not_overwrite_raw(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            cache = base / "cache/odds_sources/oddspapi"
            shadow = cache / "shadow/2030-01-02/1xbet/T24"
            shadow.mkdir(parents=True)
            raw = fixture_payload({"109": market((109, 1.9), (110, 2.0))})
            (shadow / "fixture_board.json").write_text(json.dumps([raw]), encoding="utf-8")
            (shadow / "batch_001.json").write_text(json.dumps([raw]), encoding="utf-8")
            (cache / "football_markets.json").write_text(json.dumps(list(DEFINITIONS.values())), encoding="utf-8")
            with override_settings(BASE_DIR=base), patch(
                "predictions.management.commands.collect_oddspapi_fallback_shadow.Command.client",
                side_effect=AssertionError("HTTP forbidden"),
            ):
                call_command("collect_oddspapi_fallback_shadow", date="2030-01-02", snapshot_label="T24")
                snapshot = OddsPapiOddsSnapshot.objects.get()
                original = snapshot.raw_data
                call_command("collect_oddspapi_fallback_shadow", date="2030-01-02", snapshot_label="T24")
            snapshot.refresh_from_db()
            self.assertEqual(snapshot.raw_data, original)
            self.assertEqual(OddsPapiOddsSnapshot.objects.count(), 1)
            self.assertEqual(CanonicalOddsQuote.objects.count(), 2)

    @patch(
        "predictions.management.commands.collect_oddspapi_fallback_shadow.resolve_fixture_mappings"
    )
    def test_only_global_has_odds_matches_become_detailed_targets(self, resolve):
        second = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=1),
        )
        with TemporaryDirectory() as directory:
            base = Path(directory)
            cache = base / "cache/odds_sources/oddspapi"
            shadow = cache / "shadow/2030-01-02/1xbet/T24"
            shadow.mkdir(parents=True)
            eligible = fixture_payload(
                {"109": market((109, 1.9), (110, 2.0))},
                fixture_id="fx-true", tournament_id="8", has_odds=True,
            )
            ineligible = fixture_payload(
                fixture_id="fx-false", tournament_id="9", has_odds=False,
            )
            (shadow / "fixture_board.json").write_text(
                json.dumps([eligible, ineligible]), encoding="utf-8"
            )
            (shadow / "batch_001.json").write_text(
                json.dumps([eligible]), encoding="utf-8"
            )
            (cache / "football_markets.json").write_text(
                json.dumps(list(DEFINITIONS.values())), encoding="utf-8"
            )
            resolve.return_value = (
                [(self.match, eligible, "inferred"), (second, ineligible, "inferred")],
                {},
            )
            with override_settings(BASE_DIR=base), patch(
                "predictions.management.commands.collect_oddspapi_fallback_shadow.Command.client",
                side_effect=AssertionError("HTTP forbidden"),
            ):
                call_command("collect_oddspapi_fallback_shadow", date="2030-01-02")
                call_command("collect_oddspapi_fallback_shadow", date="2030-01-02")

            manifest = json.loads(
                (shadow / "target_manifest.json").read_text(encoding="utf-8")
            )

        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["tournament_ids"], ["8"])
        self.assertEqual(
            [row["fixture_id"] for row in manifest["targets"]], ["fx-true"]
        )
        self.assertEqual(len(manifest["board_matches"]), 2)
        self.assertEqual(OddsPapiOddsSnapshot.objects.count(), 1)
        self.assertFalse(
            OddsPapiOddsSnapshot.objects.filter(fixture_id="fx-false").exists()
        )

    def test_dry_run_performs_no_database_writes_or_detailed_call(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            shadow = base / "cache/odds_sources/oddspapi/shadow/2030-01-02/1xbet/T24"
            shadow.mkdir(parents=True)
            (shadow / "fixture_board.json").write_text(json.dumps([fixture_payload()]), encoding="utf-8")
            before = (OddsPapiOddsSnapshot.objects.count(), ExternalMatchId.objects.count())
            with override_settings(BASE_DIR=base), patch(
                "predictions.management.commands.collect_oddspapi_fallback_shadow.Command.client",
                side_effect=AssertionError("HTTP forbidden"),
            ):
                call_command("collect_oddspapi_fallback_shadow", date="2030-01-02", dry_run=True)
            self.assertEqual(before, (OddsPapiOddsSnapshot.objects.count(), ExternalMatchId.objects.count()))


class ReportTests(DatabaseFixtureMixin, TestCase):
    def setUp(self):
        self.second = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=1),
        )
        ApiFootballOddsSnapshot.objects.create(
            match=self.match, fixture_id="api-1", snapshot_label="T24",
            kickoff=KICKOFF, captured_at=CAPTURED, hours_to_kickoff=24,
            available=True, bookmaker_count=1, bet_count=1,
        )
        snapshot = self.snapshot(
            match=self.second, fixture_id="fx-2", kickoff=self.second.start_timestamp,
            raw_data=fixture_payload({"113": market((113, 1.8), (114, 2.0))}, fixture_id="fx-2"),
        )
        normalize_snapshot(snapshot, DEFINITIONS)

    def test_union_adds_unique_oddspapi_recovery(self):
        report = build_shadow_report(date(2030, 1, 2), "T24", "1xbet")
        self.assertEqual(report["union"]["api_football_odds_enabled"], 1)
        self.assertEqual(report["union"]["oddspapi_unique_recovered"], 1)
        self.assertEqual(report["union"]["api_union_oddspapi_odds_enabled"], 2)

    @patch("requests.Session.get", side_effect=AssertionError("report must be offline"))
    def test_report_is_offline_and_market_coverage_uses_canonical_quotes(self, _get):
        report = build_shadow_report(date(2030, 1, 2), "T24", "1xbet")
        coverage = report["canonical_market_coverage_among_oddspapi_snapshots"]
        self.assertEqual(coverage["home_team_total"]["count"], 1)
        self.assertEqual(coverage["1x2"]["count"], 0)

    def test_freshness_buckets_and_oldest_quotes(self):
        snapshot = OddsPapiOddsSnapshot.objects.get(match=self.second)
        quotes = list(snapshot.canonical_quotes.order_by("pk"))
        quotes[0].source_updated_at = quotes[0].captured_at - timedelta(minutes=15)
        quotes[0].save(update_fields=["source_updated_at"])
        quotes[1].source_updated_at = quotes[1].captured_at - timedelta(hours=49)
        quotes[1].save(update_fields=["source_updated_at"])

        report = build_shadow_report(date(2030, 1, 2), "T24", "1xbet")
        quality = report["source_quality"]
        self.assertEqual(quality["price_change_age_buckets"]["0_15m"], 1)
        self.assertEqual(quality["price_change_age_buckets"]["gt_48h"], 1)
        self.assertNotIn("quote_age_seconds", quality)
        self.assertNotIn("quote_age_buckets", quality)
        self.assertEqual(quality["oldest_quotes"][0], {
            "match": "Alpha - Beta",
            "fixture_id": "fx-2",
            "market_family": "TEAM_TOTAL",
            "source_market_id": "113",
            "source_updated_at": quotes[1].source_updated_at.isoformat(),
            "captured_at": quotes[1].captured_at.isoformat(),
            "price_change_age_seconds": 49 * 60 * 60,
        })

    def test_fallback_funnel_rates_gap_and_cached_timestamps(self):
        third = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=2),
        )
        fourth = Match.objects.create(
            home_team=self.home, away_team=self.away, tournament=self.tournament,
            season=self.season, start_timestamp=KICKOFF + timedelta(hours=3),
        )
        with TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            board_path = cache_dir / "fixture_board.json"
            batch_path = cache_dir / "batch_001.json"
            board_path.write_text(json.dumps([
                fixture_payload(fixture_id="fx-2", has_odds=True),
                fixture_payload(fixture_id="fx-3", has_odds=True),
                fixture_payload(fixture_id="fx-4", has_odds=False),
            ]), encoding="utf-8")
            batch_path.write_text(
                json.dumps([fixture_payload(fixture_id="fx-2")]),
                encoding="utf-8",
            )
            board_time = CAPTURED.timestamp()
            batch_time = (CAPTURED + timedelta(seconds=12)).timestamp()
            os.utime(board_path, (board_time, board_time))
            os.utime(batch_path, (batch_time, batch_time))
            manifest = {
                "tournament_ids": ["8"],
                "targets": [
                    {
                        "local_match_id": self.second.pk,
                        "fixture_id": "fx-2",
                        "tournament_id": "8",
                    },
                    {
                        "local_match_id": third.pk,
                        "fixture_id": "fx-3",
                        "tournament_id": "8",
                    },
                    {
                        "local_match_id": fourth.pk,
                        "fixture_id": "fx-4",
                        "tournament_id": "8",
                    },
                ],
            }
            report = build_shadow_report(
                date(2030, 1, 2), "T24", "1xbet", manifest, cache_dir
            )

        self.assertEqual(report["fallback_gaps"], {
            "api_football_missing": 3,
            "oddspapi_board_matched": 3,
            "oddspapi_board_has_odds": 2,
            "oddspapi_board_no_odds": 1,
            "oddspapi_unmatched_or_ambiguous": 0,
            "detailed_targets": 2,
            "detailed_returned": 1,
            "detailed_availability_gap": 1,
        })
        self.assertEqual(report["rates"], {
            "board_match_rate": 1.0,
            "board_odds_rate": 0.6667,
            "detailed_return_rate": 0.5,
            "final_recovery_rate": 0.3333,
        })
        timing = report["fetch_timing"]
        self.assertEqual(timing["board_to_batch_seconds"]["batch_001"], 12.0)
        self.assertEqual(timing["timestamp_source"], "cache_file_mtime")
        self.assertIsNotNone(timing["fixture_board_fetched_at"])
        self.assertIsNotNone(timing["batch_fetched_at"]["batch_001"])


class PriceChangeAgeBucketTests(SimpleTestCase):
    def test_labels_are_mutually_exclusive_without_changing_boundaries(self):
        cases = (
            (15 * 60, "0_15m"),
            (15 * 60 + 1, "15m_1h"),
            (60 * 60 + 1, "1h_3h"),
            (3 * 60 * 60 + 1, "3h_6h"),
            (6 * 60 * 60 + 1, "6h_12h"),
            (12 * 60 * 60 + 1, "12h_24h"),
            (24 * 60 * 60 + 1, "24h_48h"),
            (48 * 60 * 60 + 1, "gt_48h"),
        )
        for age_seconds, expected in cases:
            with self.subTest(age_seconds=age_seconds):
                self.assertEqual(_price_change_age_bucket(age_seconds), expected)


class MissingTargetReportTests(SimpleTestCase):
    def test_legacy_79_target_manifest_uses_corrected_board_semantics(self):
        with TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            targets = [
                {"fixture_id": f"fx-{index}", "tournament_id": "1"}
                for index in range(79)
            ]
            board = [
                {
                    "fixtureId": f"fx-{index}",
                    "tournamentId": "1",
                    "hasOdds": index < 50,
                }
                for index in range(79)
            ]
            returned = [{"fixtureId": f"fx-{index}"} for index in range(50)]
            (cache_dir / "target_manifest.json").write_text(json.dumps({
                "schema_version": 1,
                "date": "2026-09-28",
                "bookmaker": "1xbet",
                "snapshot_label": "T24",
                "tournament_ids": ["1"],
                "targets": targets,
            }), encoding="utf-8")
            (cache_dir / "fixture_board.json").write_text(
                json.dumps(board), encoding="utf-8"
            )
            (cache_dir / "batch_001.json").write_text(
                json.dumps(returned), encoding="utf-8"
            )

            report = build_missing_targets_report(cache_dir)

        self.assertEqual(
            (report["target_count"], report["returned_count"], report["missing_count"]),
            (50, 50, 0),
        )
        self.assertEqual(report["detailed_availability_gap"], 0)
        self.assertEqual(
            report["fixture_board_consistency"]["board_detailed_cross_tab"],
            {
                "has_odds_true_returned": 50,
                "has_odds_true_missing": 0,
                "has_odds_false_returned": 0,
                "has_odds_false_missing": 29,
            },
        )

    @patch("requests.Session.get", side_effect=AssertionError("audit must be offline"))
    def test_reports_exact_missing_targets_by_tournament_and_batch(self, _get):
        with TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            manifest = {
                "date": "2030-01-02",
                "bookmaker": "1xbet",
                "snapshot_label": "T24",
                "tournament_ids": ["1", "2", "3", "4", "5", "6"],
                "targets": [
                    {"fixture_id": "fx-1", "tournament_id": "1"},
                    {"fixture_id": "fx-2", "tournament_id": "1"},
                    {"fixture_id": "fx-3", "tournament_id": "6"},
                ],
            }
            (cache_dir / "target_manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            (cache_dir / "fixture_board.json").write_text(
                json.dumps([
                    {
                        "fixtureId": "fx-1",
                        "tournamentId": "1",
                        "participant1Name": "Alpha",
                        "participant2Name": "Beta",
                        "hasOdds": True,
                        "bookmakers": ["1xbet", "pinnacle"],
                        "startTime": "2030-01-02T12:00:00Z",
                        "updatedAt": "2030-01-01T12:00:00Z",
                    },
                    {
                        "fixtureId": "fx-2",
                        "tournamentId": "1",
                        "participant1Name": "Gamma",
                        "participant2Name": "Delta",
                        "hasOdds": True,
                        "updatedAt": "2030-01-01T12:01:00Z",
                    },
                    {
                        "fixtureId": "fx-3",
                        "tournamentId": "6",
                        "participant1Name": "Epsilon",
                        "participant2Name": "Zeta",
                        "hasOdds": False,
                    },
                ]),
                encoding="utf-8",
            )
            (cache_dir / "batch_001.json").write_text(
                json.dumps([{"fixtureId": "fx-1"}, {"fixtureId": "extra"}]),
                encoding="utf-8",
            )

            report = build_missing_targets_report(cache_dir)

        self.assertEqual(report["missing_target_fixture_ids"], ["fx-2"])
        self.assertEqual(
            (report["target_count"], report["returned_count"], report["missing_count"]),
            (2, 1, 1),
        )
        self.assertEqual(report["detailed_availability_gap"], 1)
        diagnostic = report["fixture_board_consistency"]
        self.assertEqual(diagnostic["board_detailed_cross_tab"], {
            "has_odds_true_returned": 1,
            "has_odds_true_missing": 1,
            "has_odds_false_returned": 0,
            "has_odds_false_missing": 1,
        })
        self.assertEqual(diagnostic["unclassified_target_fixture_ids"], [])
        first = diagnostic["targets"][0]
        self.assertEqual(first["fixture_id"], "fx-1")
        self.assertEqual(first["tournament_id"], "1")
        self.assertEqual(first["manifest_tournament_id"], "1")
        self.assertTrue(first["tournament_id_matches_manifest"])
        self.assertEqual(first["teams"], {"home": "Alpha", "away": "Beta"})
        self.assertTrue(first["global_has_odds"])
        self.assertEqual(
            first["explicit_bookmaker_availability_metadata"],
            {"bookmakers": ["1xbet", "pinnacle"]},
        )
        self.assertTrue(first["board_explicit_1xbet"])
        self.assertEqual(first["board_provider_timestamps"], {
            "startTime": "2030-01-02T12:00:00Z",
            "updatedAt": "2030-01-01T12:00:00Z",
        })
        self.assertTrue(first["appeared_in_detailed_batch_response"])
        self.assertEqual(report["tournaments"][0]["missing_fixture_ids"], ["fx-2"])
        self.assertEqual(report["batches"][0]["returned_fixture_ids"], ["fx-1"])
        self.assertFalse(report["batches"][1]["cache_present"])
        self.assertEqual(report["batches"][1]["missing_fixture_ids"], [])

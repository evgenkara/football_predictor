"""Strict full-match market normalization and pre-match audit tests."""

from collections import defaultdict, Counter
from datetime import datetime, timezone

import pytest

from predictions.services.model_arena.market_universe_audit import (
    audit_snapshots, local_day, normalize_market, normalize_outcome,
    normalize_snapshot, odds_bucket, render_report, snapshot_valid, valid_odds,
)


NOW = datetime(2026, 9, 20, 12, tzinfo=timezone.utc)


def snapshot(match_id=1, captured="2026-09-19T12:00:00+00:00",
             updated="2026-09-19T11:00:00+00:00",
             kickoff="2026-09-20T11:00:00+00:00", raw=None):
    return dict(id=match_id, match_id=match_id, available=True,
                kickoff=kickoff, captured_at=captured, source_updated_at=updated,
                raw_data=raw if raw is not None else {"response": [{"bookmakers": []}]})


def sample_raw():
    return {"response": [{"bookmakers": [
        {"id": 1, "name": "A", "bets": [
            {"id": 1, "name": "Match Winner", "values": [
                {"value": "Home", "odd": "1.50"}, {"value": "Draw", "odd": "3.00"},
                {"value": "Away", "odd": "5.00"}]},
            {"id": 12, "name": "Double Chance", "values": [
                {"value": "Home/Draw", "odd": "1.50"},
                {"value": "Draw/Home", "odd": "1.50"},
                {"value": "Away/Home", "odd": "2.00"}]},
            {"id": 4, "name": "Asian Handicap", "values": [
                {"value": "Home -0.25", "odd": "1.90"},
                {"value": "Away +0.25", "odd": "1.90"}]},
            {"id": 5, "name": "Goals Over/Under", "values": [
                {"value": "Over 2.5", "odd": "2.00"},
                {"value": "Under 2.5", "odd": "1.80"}]},
            {"id": 8, "name": "Both Teams Score", "values": [
                {"value": "Yes", "odd": "1.80"}, {"value": "No", "odd": "2.10"}]},
            {"id": 16, "name": "Total - Home", "values": [
                {"value": "Over 1.5", "odd": "2.20"},
                {"value": "Under 1.5", "odd": "1.70"}]},
            {"id": 2, "name": "Home/Away", "values": [
                {"value": "Home", "odd": "1.50"}, {"value": "Away", "odd": "2.50"}]},
        ]},
        {"id": 2, "name": "B", "bets": [
            {"id": 12, "name": "Double Chance", "values": [
                {"value": "Home/Draw", "odd": "1.70"}]},
        ]},
    ]}]}


def test_market_name_and_dnb_are_explicit_full_match_only():
    assert normalize_market(12, "Double Chance") == ("DOUBLE_CHANCE", None)
    assert normalize_market(12, "Double chance") == (None, "inconsistent_naming")
    assert normalize_market(2, "Home/Away") == (None, None)
    assert normalize_market(109, "Draw No Bet (1st Half)") == (None, None)
    assert normalize_market(999, "Draw No Bet") == ("DNB", None)


def test_double_chance_aliases_and_market_lines():
    assert normalize_outcome("DOUBLE_CHANCE", "Home/Draw") == (None, "1X")
    assert normalize_outcome("DOUBLE_CHANCE", "Draw/Home") == (None, "1X")
    assert normalize_outcome("DOUBLE_CHANCE", "Away/Home") == (None, "12")
    assert normalize_outcome("DOUBLE_CHANCE", "Draw/Away") == (None, "X2")
    assert normalize_outcome("ASIAN_HANDICAP", "Home -0.25") == (-.25, "HOME")
    assert normalize_outcome("ASIAN_HANDICAP", "Away +0") == (0.0, "AWAY")
    assert normalize_outcome("ASIAN_HANDICAP", "Home -wat") is None
    assert normalize_outcome("TOTAL_GOALS", "Over 2.5") == (2.5, "OVER")
    assert normalize_outcome("TEAM_TOTALS", "Under 1.5", 17) == (1.5, "AWAY_UNDER")
    assert normalize_outcome("TOTAL_GOALS", "Over wat") is None


def test_bucket_boundaries_and_invalid_odds():
    assert [odds_bucket(x) for x in (1.19, 1.2, 1.4, 1.6, 1.8, 2, 2.25, 2.5, 2.75, 3, 3.01)] == [
        "<1.20", "1.20-1.39", "1.40-1.59", "1.60-1.79", "1.80-1.99",
        "2.00-2.24", "2.25-2.49", "2.50-2.74", "2.75-3.00", "2.75-3.00", ">3.00"]
    assert valid_odds(None)[1] == "missing_odds"
    assert valid_odds("bad")[1] == "malformed_values"
    assert valid_odds("1.0")[1] == "impossible_odds"
    assert valid_odds("2.0") == (2.0, None)


def test_pre_match_timestamp_strict_and_kyiv_dst():
    assert snapshot_valid(snapshot(), NOW) is None
    assert snapshot_valid(snapshot(captured="2026-09-20T11:00:00+00:00"), NOW) == "post_kickoff_timestamp"
    assert snapshot_valid(snapshot(updated="2026-09-20T11:00:00+00:00"), NOW) == "post_kickoff_timestamp"
    assert snapshot_valid(snapshot(updated=None), NOW) == "missing_or_naive_timestamp"
    assert local_day("2026-10-24T21:30:00+00:00") == "2026-10-25"
    assert local_day("2026-10-25T22:30:00+00:00") == "2026-10-26"


def test_bookmaker_dedupe_median_best_and_unique_opportunities():
    quality = defaultdict(Counter)
    s = snapshot(raw=sample_raw())
    s["as_of"] = NOW
    rows = normalize_snapshot(s, quality)
    dc = [row for row in rows if row["market_family"] == "DOUBLE_CHANCE" and row["outcome"] == "1X"]
    assert len(dc) == 1
    assert dc[0]["bookmaker_count"] == 2
    assert dc[0]["median_odds"] == 1.6
    assert dc[0]["best_odds"] == 1.7
    assert quality["DOUBLE_CHANCE"]["duplicate_outcomes"] == 1
    assert quality["DOUBLE_CHANCE"]["matches_with_one_sided_market_line"] == 1
    assert all(row["market_family"] != "DNB" for row in rows)
    keys = {(row["match_id"], row["market_family"], row["line"], row["outcome"]) for row in rows}
    assert len(keys) == len(rows)


def test_invalid_odds_are_excluded_from_inventory():
    raw = sample_raw()
    btts = next(bet for bet in raw["response"][0]["bookmakers"][0]["bets"] if bet["id"] == 8)
    btts["values"][0]["odd"] = "1.0"
    quality = defaultdict(Counter)
    s = snapshot(raw=raw)
    s["as_of"] = NOW
    rows = normalize_snapshot(s, quality)
    assert [(r["outcome"], r["median_odds"]) for r in rows if r["market_family"] == "BTTS"] == [("NO", 2.1)]
    assert quality["BTTS"]["impossible_odds"] == 1


def test_audit_deterministic_and_no_post_match_rows():
    good = snapshot(raw=sample_raw())
    bad = snapshot(match_id=2, captured="2026-09-20T12:00:00+00:00", raw=sample_raw())
    a, inventory_a, hash_a = audit_snapshots([good, bad], NOW)
    b, inventory_b, hash_b = audit_snapshots([good, bad], NOW)
    assert a == b and inventory_a == inventory_b and hash_a == hash_b
    assert a["source_stats"]["post_kickoff_timestamp"] == 1
    assert a["historical"]["coverage"]["DOUBLE_CHANCE"]["matches_with_market"] == 1
    assert a["historical"]["coverage"]["DNB"]["matches_with_market"] == 0
    assert all(row["pre_match_valid"] for row in inventory_a)


def test_latest_valid_snapshot_per_match_and_report_render():
    newer = snapshot(raw=sample_raw())
    newer["id"] = 20
    older = snapshot(raw={"response": [{"bookmakers": []}]})
    older["id"] = 10
    older["captured_at"] = "2026-09-18T12:00:00+00:00"
    report, inventory, digest = audit_snapshots([newer, older], NOW)
    assert report["source_stats"]["deduplicated_valid_snapshots"] == 1
    assert report["historical"]["coverage"]["1X2"]["matches_with_market"] == 1
    assert len({(r["match_id"], r["market_family"], r["line"], r["outcome"]) for r in inventory}) == len(inventory)
    report["source_sha256"] = digest
    report["source_discovery"] = {"oddspapi_prospective_bet_rows": 0,
                                  "oddspapi_historical_cache_files": 0}
    from predictions.services.model_arena.market_universe_audit import scorecard, recommend
    report["scorecard"] = scorecard(report)
    report["recommended_next_experiment"] = recommend(report)
    report_again, _, digest_again = audit_snapshots([newer, older], NOW)
    report_again.update(source_sha256=digest_again, source_discovery=report["source_discovery"],
                        scorecard=scorecard(report_again),
                        recommended_next_experiment=recommend(report_again))
    assert render_report(report) == render_report(report_again)
